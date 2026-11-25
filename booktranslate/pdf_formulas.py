"""Keep legacy-font mathematical notation as small, source-backed crops.

Only symbolic fragments containing private-use glyphs trigger preservation.
Nearby prose is never substituted with source images. Saved translations and
their review checkpoints remain untouched.
"""
import unicodedata
import pymupdf as fitz


def symbolic(text):
    def variable(word):
        if not all(c.isascii() or 'GREEK' in unicodedata.name(c,'') for c in word):return False
        return (len(word)==1 or (len(word)<=5 and word.isupper()) or
                word in {'sin','cos','tan','log','ln','exp','max','min'} or
                (len(word)==2 and word[0].isupper() and word[1] in 'ijt'))
    return (0<len(text.strip())<=120 and
            all(variable(word) for word in
                ''.join(c if c.isalpha() else ' ' for c in text).split()))


def preserve_formulas(nodes,rows,pdf):
    candidates={};seeds=[]
    for index,node in enumerate(nodes):
        if node['kind']!='text' or len(node['ids'])!=1:continue
        row=rows[node['ids'][0]];text=row['source'];meta=row['meta']
        if not symbolic(text) or not meta.get('bbox'):continue
        page=node['page'];box=fitz.Rect(meta['bbox'])
        if not 1<=page<=len(pdf) or box.is_empty or not pdf[page-1].rect.contains(box):continue
        candidates[index]=(page,box)
        if any(unicodedata.category(c)=='Co' for c in text):seeds.append(index)
    used=set();replacements={}
    for seed in seeds:
        if seed in used:continue
        page,box=candidates[seed];box=fitz.Rect(box);group={seed};changed=True
        # Formula components can overlap geometrically while being far apart
        # in extraction order (subscripts, hats, numerators, vector operators).
        drawings=[fitz.Rect(d['rect']) for d in pdf[page-1].get_drawings()]
        while changed:
            changed=False;near=box+(-3,-3,3,3)
            for index,(pn,bbox) in candidates.items():
                if index in used or index in group or pn!=page:continue
                if near.intersects(bbox):box|=bbox;group.add(index);changed=True
            for drawing in drawings:
                # Exclude table borders / long rules. Small vector operators
                # are essential: sums, fraction bars and radicals may be paths.
                if drawing.width>60 or drawing.height>35:continue
                padded=drawing+(-.5,-.5,.5,.5)
                if (box+(-3,-3,3,3)).intersects(padded) and not box.contains(padded):
                    box|=padded;changed=True
        clip=(box+(-1.5,-1.5,1.5,1.5))&pdf[page-1].rect
        # Never hide or reproduce surrounding prose in a formula crop.
        others=[fitz.Rect(rows[bid]['meta']['bbox']) for i,n in enumerate(nodes)
                if i not in group and n.get('page')==page
                for bid in (n.get('ids',[])+[bid for row in n.get('cells',[]) for cell in row for bid in cell])
                if rows[bid]['meta'].get('bbox')]
        if clip.width>pdf[page-1].rect.width*.5 or clip.height>80 or any(clip.intersects(b) for b in others):continue
        first=min(group);used.update(group)
        replacements[first]={'kind':'formula','page':page,'source_clip':list(clip),
                             'ids':[bid for i in sorted(group) for bid in nodes[i]['ids']]}
    return [replacements[i] if i in replacements else node for i,node in enumerate(nodes)
            if i not in used or i in replacements]
