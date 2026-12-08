"""Independent post-export checks before the workflow publishes a book."""
from collections import Counter
from pathlib import Path
import re
import zipfile
import hashlib
import pymupdf
from .epub import parse_xml,local
from .export import validate_coverage, combined, sanitize_pdf_text, safe_url
from .store import Store
from .model import sha256
from .pdf_text_check import normalized_text,TableTextCheck,footnote_cutoff_y
from .pdf_structure import presentation,publication_images,LAYOUT_KEYWORD,navigation_title,image_pixmap
from .units import strip_inline_links


def verify_output(job,path,*,allow_reader_metadata=False):
    path=Path(path)
    with Store.open(job) as s:
        s.validate();doc=s.meta('document');rows={r['id']:r for r in s.rows()}
        validate_coverage(doc,rows)
        if doc.get('partial') or any(not r['translation'] or r['status'] in ('pending','error') for r in rows.values()):
            raise ValueError('Неполную книгу нельзя публиковать')
        result={'format':doc['format'],'blocks':len(rows),'sha256':sha256(path)}
        if doc['format']=='epub':
            groups={}
            for n in doc['nodes']:groups.setdefault(n['member'],[]).append(n)
            with zipfile.ZipFile(s.job/'source.epub') as original,zipfile.ZipFile(path) as output:
                reader_metadata={'META-INF/calibre_bookmarks.txt'} if allow_reader_metadata else set()
                original_names=list(dict.fromkeys(n for n in original.namelist() if n not in reader_metadata))
                output_names=[n for n in output.namelist() if n not in reader_metadata]
                if len(output_names)!=len(set(output_names)):raise ValueError('Duplicate EPUB entries in output')
                if output.testzip() or Counter(original_names)!=Counter(output_names):raise ValueError('EPUB resources lost or corrupted')
                if allow_reader_metadata:result['reader_metadata_present']=bool(set(output.namelist())&reader_metadata)
                if output.namelist()[0]!='mimetype' or output.getinfo('mimetype').compress_type!=0:raise ValueError('Invalid EPUB mimetype order')
                untouched=0;slots=0
                for name in original_names:
                    if name in reader_metadata:continue
                    a=original.read(name);b=output.read(name)
                    if name not in groups and name!=doc['opf']:
                        if a!=b:raise ValueError('Original resource changed: '+name)
                        untouched+=1
                    if name in groups or name==doc['opf']:
                        x=list(parse_xml(a).iter());y=list(parse_xml(b).iter())
                        if len(x)!=len(y) or any(u.tag!=v.tag for u,v in zip(x,y)):raise ValueError('XML structure changed: '+name)
                        textattrs={(n['index'],n['field'][1:]) for n in groups.get(name,[]) if n['field'].startswith('@')}
                        fields={(n['index'],n['field']) for n in groups.get(name,[]) if not n['field'].startswith('@')}
                        for i,(u,v) in enumerate(zip(x,y)):
                            for field in ('text','tail'):
                                if (i,field) not in fields and not (name==doc['opf'] and local(u)=='language' and field=='text'):
                                    if getattr(u,field)!=getattr(v,field):raise ValueError('Untouched XML text changed: '+name)
                            for attr in set(u.attrib)|set(v.attrib):
                                if (i==0 and local(u)=='html' and attr in ('lang','{http://www.w3.org/XML/1998/namespace}lang')) or (i,attr) in textattrs:continue
                                if u.get(attr)!=v.get(attr):raise ValueError('XML attribute changed: '+name+' '+attr)
                        for n in groups.get(name,[]):
                            el=y[n['index']]
                            text=el.get(n['field'][1:]) if n['field'].startswith('@') else getattr(el,n['field'])
                            if text!=n['prefix']+combined(n['ids'],rows)+n['suffix']:raise ValueError('Translated slot mismatch')
                            slots+=1
                    if name.lower().endswith(('.xml','.opf','.ncx','.xhtml','.html','.svg')):parse_xml(b)
                result.update(unchanged_resources=untouched,verified_slots=slots,markup_links_preserved=True)
        else:
            norm=normalized_text
            with pymupdf.open(path) as output:
                reader=LAYOUT_KEYWORD in (output.metadata.get('keywords') or '')
                if not reader and len(output)<len(doc['selected_pages']):raise ValueError('Missing PDF source pages')
                layout=presentation(s,rows) if reader else doc
                omit_figures=reader and 'reader-no-figures' in (output.metadata.get('keywords') or '')
                # The exporter reserves the bottom 38pt for its own page number.
                # Exclude that footer so a paragraph split across pages remains
                # contiguous; all expected body words/numbers are still required.
                text=norm(''.join(p.get_text(clip=pymupdf.Rect(0,0,p.rect.width,p.rect.height-38)) for p in output))
                body_text=norm(''.join(p.get_text(clip=pymupdf.Rect(0,0,p.rect.width,footnote_cutoff_y(p))) for p in output))
                formulas=[n for n in layout['nodes'] if n['kind']=='formula']
                formula_ids={bid for n in formulas for bid in n['ids']}
                footnote_ids={bid for n in layout['nodes'] if n.get('footnote') for bid in n.get('ids',())}
                missing=[bid for bid,r in rows.items() if bid not in formula_ids and norm(strip_inline_links(r['translation'])) not in text and (bid in footnote_ids or norm(strip_inline_links(r['translation'])) not in body_text)]
                if missing:
                    cells={}
                    for node in layout['nodes']:
                        if node['kind']!='table':continue
                        ratios=node.get('col_ratios');spans_grid=node.get('cell_spans')
                        for r_idx,row in enumerate(node['cells']):
                            col_pos=0
                            for c_idx,ids in enumerate(row):
                                span=int(spans_grid[r_idx][c_idx]) if spans_grid and r_idx<len(spans_grid) and c_idx<len(spans_grid[r_idx]) else 1
                                for bid in ids:cells[bid]=(node,col_pos,span)
                                col_pos+=max(1,span)
                    table_text=TableTextCheck(output)
                    unresolved=[]
                    for bid in missing:
                        if bid not in cells:unresolved.append(bid);continue
                        table,col,span=cells[bid];ratios=table.get('col_ratios')
                        count=len(ratios) if ratios else len(table['cells'][0])
                        # Find header cell at physical column `col` in row 0
                        header=''
                        h_pos=0;h_spans=table.get('cell_spans',[[]])[0] if table.get('cell_spans') else []
                        for hc_idx,h_ids in enumerate(table['cells'][0]):
                            hs=int(h_spans[hc_idx]) if hc_idx<len(h_spans) else 1
                            if h_pos<=col<h_pos+hs:
                                header=strip_inline_links(combined(h_ids,rows));break
                            h_pos+=max(1,hs)
                        if not table_text.contains(strip_inline_links(rows[bid]['translation']),count,col,header,col_ratios=ratios,col_span=span):
                            unresolved.append(bid)
                    missing=unresolved
                if missing:raise ValueError('PDF text missing: '+', '.join(missing[:10]))
                for asset,digest in (s.meta('workflow_asset_hashes') or {}).items():
                    if sha256(s.job/asset)!=digest:raise ValueError('PDF source asset changed: '+asset)
                def pixels(pix):
                    if pix.colorspace is not None and pix.colorspace.n!=3:pix=pymupdf.Pixmap(pymupdf.csRGB,pix)
                    if pix.alpha:pix=pymupdf.Pixmap(pix,0)
                    return (pix.width,pix.height,hashlib.sha256(pix.samples).hexdigest())
                expected_images={pixels(image_pixmap(s,n)) for n in layout['nodes'] if n['kind']=='image'} if not omit_figures else set()
                formula_images=Counter(pixels(image_pixmap(s,n)) for n in formulas)
                actual_images=set();image_counts=Counter()
                links=[]
                for page in output:
                    links.extend(page.get_links())
                    # get_image_info describes rendered images, unlike unused XObjects.
                    for info in page.get_image_info(xrefs=True):
                        if info['xref']:
                            identity=pixels(pymupdf.Pixmap(output,info['xref']))
                            actual_images.add(identity);image_counts[identity]+=1
                if formula_images-image_counts:raise ValueError('PDF formula image missing or changed')
                if not expected_images.issubset(actual_images):raise ValueError('PDF output image missing or changed')
                if reader and actual_images!=expected_images|set(formula_images):raise ValueError('Unexpected PDF page image')
                # PDF annotations may carry a trailing CR from the source;
                # ReportLab's markup parser removes boundary whitespace. Keep
                # every actual URI character, including path/query/fragment.
                uri=lambda value:value.strip(' \t\r\n')
                expected_urls={uri(link['uri']) for page in doc['pages'] for link in page['links'] if link['kind']=='uri' and safe_url(uri(link['uri']))}
                actual_urls={uri(link.get('uri') or '') for link in links if link['kind']==pymupdf.LINK_URI}
                if not expected_urls.issubset(actual_urls):raise ValueError('PDF output link missing')
                if reader:
                    page_pairs={(p['page'],link['page']) for p in doc['pages'] for link in p['links'] if link['kind']=='page' and link['page'] in doc['selected_pages']}
                    needed_gotos=len(doc.get('outlines',[]))+len(page_pairs)
                else:
                    needed_gotos=len(doc.get('outlines',[]))+sum(link['kind']=='page' and link['page'] in doc['selected_pages'] for p in doc['pages'] for link in p['links'])
                gotos=[link for link in links if
                       (link['kind']==pymupdf.LINK_GOTO and isinstance(link.get('page'),int) and 0<=link['page']<len(output)) or
                       (link['kind']==pymupdf.LINK_NAMED and str(link.get('page','')).isdigit() and 1<=int(link['page'])<=len(output))]
                if len(gotos)<needed_gotos:raise ValueError('PDF internal link missing')
                toc=output.get_toc()
                if reader:
                    wanted=[];previous=-1
                    for n in layout['nodes']:
                        if n['kind']=='heading' and n.get('toc_include',True):
                            level=min(n.get('heading_level',2)-1,previous+1);previous=level
                            title=' '.join(sanitize_pdf_text(strip_inline_links(n.get('toc_title',navigation_title(combined(n['ids'],rows))))).split())
                            wanted.append((level+1,title))
                    if Counter(wanted)!=Counter((entry[0],' '.join(entry[1].split())) for entry in toc):raise ValueError('PDF chapter navigation missing or changed')
                    result.update(layout_version=2,verified_headings=len(wanted),
                                  figures_omitted_by_request=omit_figures,
                                  omitted_page_snapshots=sum(n['kind']=='image' for n in doc['nodes'])-len(publication_images(doc)))
                elif not {f'Страница источника {n}' for n in doc['selected_pages']}.issubset({entry[1] for entry in toc}):
                    raise ValueError('PDF navigation outline missing')
                if any(not 1<=entry[2]<=len(output) for entry in toc):raise ValueError('PDF navigation target outside document')
                result.update(output_pages=len(output),verified_text_blocks=len(rows)-len(formula_ids),
                              verified_formula_blocks=len(formula_ids),verified_formulas=len(formulas),source_assets_verified=True,
                              verified_images=len(expected_images),links_and_navigation_verified=True)
        return result
