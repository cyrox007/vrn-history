"""Research-only held-out page comparison using unchanged full-page pilot metrics."""
import argparse
import json
from pathlib import Path

from PIL import Image
import ocr_fullpage_layout_pilot as prior

# Distinct pages, selected by visual full-page annotation completeness prior to OCR.
# Margin numbers are read adjacent to their line; the two-column index is left then right.
prior.PAGES = (
    ('bsb10234118', '0042', 'grc+lat', list(range(24)) + [25, 24] + list(range(26, 36))),
    ('bsb10234118', '0117', 'grc+lat', list(range(38))),
    ('sophoclesplaysa05campgoog', '0336', 'grc+eng', [0, 2, 1] + list(range(3, 98))),
)
RULE = 'projection_psm6 iff unchanged image-only partition contains a vertical split (two adjacent blocks with identical top/bottom and a shared internal x edge); otherwise baseline_psm3'
EXCLUSIONS = {
    'sophoclesplaysa05campgoog_0094': 'visible margin number unannotated',
    'sophoclesplaysa05campgoog_0099': 'visible page number and lower line unannotated',
    'sophoclesplaysa05campgoog_0136': 'last coordinate rectangle spans both lower columns',
    'sophoclesplaysa05campgoog_0137': 'visible page number and bottom text uncovered',
    'cu31924087948174_0083': 'several coordinate rectangles combine both columns',
    'sophokle1v3soph_0081_0095_0115': 'merged column rectangles and unavailable German weight in the pinned prior model set',
    'cu31924087948174_0035_0040': 'visible printed page numbers uncovered',
}


def choose(blocks):
    for i, a in enumerate(blocks):
        for b in blocks[i + 1:]:
            if a[1] == b[1] and a[3] == b[3] and (a[2] == b[0] or b[2] == a[0]):
                return 'projection_psm6'
    return 'baseline_psm3'


def manifest(corpus, tessdata):
    return prior.manifest(corpus, tessdata) | {
        'adaptive_script_sha256': prior.sha(Path(__file__)),
        'adaptive_rule': RULE, 'exclusions_before_ocr': EXCLUSIONS,
        'holdout_note': 'new pages, not unseen books/corpus/training data; visual completeness and order assessed by one investigator',
    }


def run(corpus, tessdata, frozen):
    if manifest(corpus, tessdata) != frozen:
        raise ValueError('frozen manifest mismatch')
    cases = []
    for book, page, lang, order in prior.PAGES:
        path, gt, _ = prior.reference(corpus, book, page, order)
        with Image.open(path) as source:
            image = source.convert('L')
            blocks = prior.split_layout(image)
            selected = choose(blocks)  # fixed, image-only, BEFORE either inference
            baseline = prior.ocr(image, tessdata, lang, 3, (0, 0))
            split = []
            for block in blocks:
                split.extend(prior.ocr(image.crop(block), tessdata, lang, 6, block[:2]))
        scores = {'baseline_psm3': prior.score(gt, baseline), 'projection_psm6': prior.score(gt, split)}
        cases.append({'book': book, 'page': page, 'languages': lang,
                      'automatic_blocks': [list(b) for b in blocks], 'selected_mode': selected,
                      **scores, 'adaptive': scores[selected]})
    return {'manifest': frozen, 'cases': cases,
            'note': 'Adaptive chooses before OCR, compares to both existing modes, not a production decision or independent corpus generalization.'}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('mode', choices=('freeze', 'run'))
    p.add_argument('--corpus', type=Path, required=True)
    p.add_argument('--tessdata', type=Path, required=True)
    p.add_argument('--manifest', type=Path, required=True)
    p.add_argument('--output', type=Path)
    a = p.parse_args()
    if a.mode == 'freeze':
        prior.write(a.manifest, manifest(a.corpus, a.tessdata))
    else:
        if not a.output:
            p.error('--output required')
        prior.write(a.output, run(a.corpus, a.tessdata, json.loads(a.manifest.read_text())))


if __name__ == '__main__':
    main()
