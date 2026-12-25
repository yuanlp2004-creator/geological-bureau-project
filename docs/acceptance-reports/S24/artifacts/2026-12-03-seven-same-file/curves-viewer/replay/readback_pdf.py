from collections import Counter
from pathlib import Path
import hashlib
import json
import os
from pypdf import PdfReader
from pypdf.generic import ContentStream

root = Path(os.environ.get("CURVES_REPLAY_OUTPUT", Path(__file__).resolve().parents[7] / "app" / ".local" / "test-runs" / "seven-same-file-curves"))
pdf=root/"new-cmt-S0-ccd1.pdf"
read=PdfReader(pdf)
assert len(read.pages)==1
page=read.pages[0]
text=page.extract_text()
operations=ContentStream(page.get_contents(), read).operations
operators=Counter(op.decode() for _,op in operations)
assert all(s in text for s in ("谱图打印","CCD 1","峰形 1","灰度 1","可见点 2048","S0")),text
assert operators["l"] >= 2047 and operators["re"] >= 2048, operators
assert abs(float(page.mediabox.width)*25.4/72-420)<.01 and abs(float(page.mediabox.height)*25.4/72-297)<.01
result={"file":pdf.name,"sha256":hashlib.sha256(pdf.read_bytes()).hexdigest().upper(),"pageCount":len(read.pages),
        "pagePt":[float(page.mediabox.width),float(page.mediabox.height)],"metadataTitle":read.metadata.title,
        "operators":{k:operators[k] for k in ("m","l","re","f","S","Tj")},"extractedText":text}
print(json.dumps(result,ensure_ascii=False,indent=2))
(root/"new-cmt-S0-ccd1-pdf-readback.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
