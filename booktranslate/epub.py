"""EPUB XML slots preserve tags/IDs/links; never unzip untrusted paths to disk."""
from pathlib import Path, PurePosixPath
import posixpath
import re
import shutil
import zipfile
from urllib.parse import unquote
from lxml import etree
from .model import add_text


def parse_xml(data):
    root=etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True, recover=False))
    dtd=root.getroottree().docinfo.internalDTD
    if (dtd is not None and list(dtd.iterentities())) or any(isinstance(el,etree._Entity) for el in root.iter()):
        raise ValueError('EPUB XML entities are unsupported; provide an entity-free EPUB')
    return root


def local(el):
    return etree.QName(el).localname.lower() if isinstance(el.tag,str) else ''


def safe_member(name):
    p=PurePosixPath(name)
    if p.is_absolute() or '..' in p.parts or '\\' in name or ':' in name or not name:
        raise ValueError('Unsafe EPUB member path')
    return name


def member_path(base, href):
    href=unquote(href.split('#')[0])
    if ':' in href or href.startswith('/') or '\\' in href:
        raise ValueError('External/invalid EPUB resource path')
    return safe_member(posixpath.normpath(posixpath.join(posixpath.dirname(base),href)))


def extract_epub(source, job, config):
    blocks=[]; nodes=[];flags=[]
    with zipfile.ZipFile(source) as z:
        raw_names=z.namelist()
        names=list(dict.fromkeys(raw_names))
        if len(raw_names)>20000 or sum(i.file_size for i in z.infolist())>1024**3:
            raise ValueError('EPUB too large')
        for name in names: safe_member(name)
        if z.read('mimetype').strip()!=b'application/epub+zip': raise ValueError('Invalid EPUB mimetype')
        container=parse_xml(z.read('META-INF/container.xml'))
        roots=container.xpath('//*[local-name()="rootfile"]')
        if not roots: raise ValueError('EPUB package not found')
        opf=safe_member(roots[0].get('full-path',''))
        package=parse_xml(z.read(opf))
        manifest={el.get('id'):el for el in package.xpath('//*[local-name()="manifest"]/*')}
        if 'META-INF/encryption.xml' in names:
            # Font obfuscation does not prevent reading the book text. Keep fonts,
            # encryption metadata and package identifiers byte-for-byte unchanged.
            font_types={'font/ttf','font/otf','font/woff','font/woff2','application/vnd.ms-opentype',
                        'application/x-font-ttf','application/x-font-truetype','application/x-font-opentype','application/font-sfnt','application/font-woff'}
            fonts={member_path(opf,item.get('href','')) for item in manifest.values()
                   if item.get('media-type') in font_types}
            encryption=parse_xml(z.read('META-INF/encryption.xml'))
            for entry in encryption:
                methods=entry.xpath('./*[local-name()="EncryptionMethod"]/@Algorithm')
                refs=entry.xpath('./*[local-name()="CipherData"]/*[local-name()="CipherReference"]/@URI')
                if (local(entry)!='encrypteddata' or len(methods)!=1 or len(refs)!=1 or
                    methods[0] not in {'http://www.idpf.org/2008/embedding','http://ns.adobe.com/pdf/enc#RC'} or
                    member_path('',refs[0]) not in fonts or member_path('',refs[0]) not in names):
                    raise ValueError('EPUB содержит неподдерживаемое шифрование. Нужен источник с доступным текстом.')
        spine=[]
        for ref in package.xpath('//*[local-name()="spine"]/*'):
            if ref.get('idref') not in manifest: raise ValueError('Broken EPUB spine')
            spine.append(ref.get('idref'))
        spine_set=set(spine)
        order=spine+[key for key in manifest if key not in spine_set]
        members=[]
        for key in order:
            item=manifest[key]
            path=member_path(opf,item.get('href',''))
            if path not in names:
                if key in spine_set:
                    raise ValueError('Missing EPUB resource: '+path)
                flags.append({'location':path,'code':'missing_manifest_resource'})
                continue
            if item.get('media-type') in ('application/xhtml+xml','application/x-dtbncx+xml','image/svg+xml'):
                members.append(path)
        # OPF title/description can also contain reader-visible text.
        members.append(opf)
        for name in dict.fromkeys(members):
            root=parse_xml(z.read(name))
            title=' '.join(root.xpath('//*[local-name()="title"]/text()'))[:300]
            for index,el in enumerate(root.iter()):
                tag=local(el)
                ancestors={local(a) for a in el.iterancestors()}
                skip=bool(ancestors.intersection({'script','style','code','pre','math'}))
                fields=['text','tail'] if tag else ['tail']
                if name==opf:
                    fields=['text'] if tag in ('title','description','subject') else []
                for field in fields+(['@alt','@title'] if name!=opf and tag else []):
                    # tail belongs to the parent, not to the element itself.
                    if skip or (field=='text' and tag in ('script','style','code','pre','math')): continue
                    if field.startswith('@'):
                        text=el.get(field[1:])
                    else: text=getattr(el,field)
                    if not text or not text.strip(): continue
                    if name.endswith('.svg') and tag not in ('text','tspan','title','desc'): continue
                    if name.endswith('.ncx') and tag!='text': continue
                    if name!=opf and 'head' in ancestors and tag!='title': continue
                    parent=el.getparent() if field=='tail' else el
                    context=' '.join(parent.itertext())[:1500] if parent is not None else text
                    ids=add_text(blocks,text,'epub_text',name,config,context=context,section=title)
                    nodes.append({'kind':'epub_slot','member':name,'index':index,'field':field,
                                  'prefix':text[:len(text)-len(text.lstrip())],
                                  'suffix':text[len(text.rstrip()):], 'ids':ids})
                if tag in ('img','svg'):
                    flags.append({'location':name,'code':'figure_labels_review'})
        if not blocks: raise ValueError('No readable text in EPUB')
    if Path(source).resolve() != (Path(job)/'source.epub').resolve():
        shutil.copyfile(source,Path(job)/'source.epub')
    return {'format':'epub','nodes':nodes,'members':list(dict.fromkeys(members)),
            'opf':opf,'flags':flags,'title':Path(source).stem,'pages':[]},blocks
