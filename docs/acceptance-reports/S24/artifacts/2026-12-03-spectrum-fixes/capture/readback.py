from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sys

from pypdf import PdfReader
from pypdf.generic import ContentStream


root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent
result = {}
for name in ('色散摄谱.pdf', '蒸发摄谱.pdf', '样品摄谱.pdf'):
    filename = root / name
    pdf = PdfReader(filename)
    assert len(pdf.pages) == 1
    page = pdf.pages[0]
    text = page.extract_text()
    counts = Counter(operation.decode() for _, operation in ContentStream(page.get_contents(), pdf).operations)
    assert all(value in text for value in ('谱图打印', 'CCD 1', '峰形 1', '灰度 1', '可见点 1024')), text
    assert counts['l'] >= 1023 and counts['re'] >= 1024, counts
    size_mm = [round(float(value) / 72 * 25.4, 3) for value in (page.mediabox.width, page.mediabox.height)]
    assert size_mm == [297, 210], size_mm
    result[name] = {'sha256': sha256(filename.read_bytes()).hexdigest(), 'pages': len(pdf.pages), 'paper_mm': size_mm,
                    'line_operators': counts['l'], 'rectangle_operators': counts['re'], 'text': text.strip()}
print(json.dumps(result, ensure_ascii=False, indent=2))
(root / '实际PDF回读.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
