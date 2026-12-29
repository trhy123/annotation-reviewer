"""Add Chinese glossary annotations to the English-control Chinese PDF."""
import argparse
from html import unescape
from pathlib import Path
import re

import pymupdf

from build_manual import CONTROL, ROOT


def key(label):
    return re.sub(r'\s+', '', label).replace('ﬁ', 'fi').replace('ﬀ', 'ff').replace('ﬂ', 'fl')


def bold_runs(block):
    for line in block.get('lines', []):
        run = []
        for span in line['spans']:
            if 'Bold' in span['font'] and span['size'] < 12:
                run.append(span)
            elif run and span['text'].strip():
                yield run
                run = []
        if run:
            yield run


def add_tips(page, terms, appearance):
    # A label may wrap in a table. Each printed line gets its own hit area.
    count = 0
    flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    for block in page.get_text('dict', flags=flags)['blocks']:
        runs = list(bold_runs(block))
        i = 0
        while i < len(runs):
            for end in range(min(i + 4, len(runs)), i, -1):
                label = key(''.join(s['text'] for run in runs[i:end] for s in run))
                if label not in terms:
                    continue
                quads = []
                for run in runs[i:end]:
                    rect = pymupdf.Rect(run[0]['bbox'])
                    for span in run[1:]:
                        rect |= pymupdf.Rect(span['bbox'])
                    quads.append(pymupdf.Quad(rect.tl, rect.tr, rect.bl, rect.br))
                comment = page.add_highlight_annot(quads)
                comment.set_info(title='Annotation Reviewer', content=terms[label])
                comment.set_opacity(0)
                page.parent.xref_set_key(comment.xref, "AP", f"<</N {appearance} 0 R>>")
                count += 1
                i = end
                break
            else:
                i += 1
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('Choose a new output file.')
    terms = {key(label): unescape(tip)
             for path in (ROOT/'docs/zh').glob('*.md')
             for tip, label in CONTROL.findall(path.read_text(encoding='utf-8'))}
    with pymupdf.open(args.source) as doc:
        # Hit areas and text are unique. The invisible appearance can be shared.
        appearance = doc.get_new_xref()
        doc.update_object(appearance, "<< /Type /XObject /Subtype /Form /BBox [0 0 1 1] >>")
        doc.update_stream(appearance, b"q Q")
        total = sum(add_tips(page, terms, appearance) for page in doc)
        if not total:
            parser.error('No matching controls. Use the Chinese manual with English controls.')
        doc.save(args.output, garbage=2, deflate=True, use_objstms=1)
    print(f'{total} tooltips in {args.output}')


if __name__ == '__main__':
    main()
