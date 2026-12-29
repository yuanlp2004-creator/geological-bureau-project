"""Read only the prefix needed to route files that share SpecDirect extensions."""
from pathlib import Path
from typing import Literal


from ..result_matrix import DAT_HEAD, EXP_SEG_PDT_HEAD, PDT_HEAD

_JET = b"\x00\x01\x00\x00Standard Jet DB\x00"
_LEGACY = {
    ".mtd": (_JET,),
    ".edt": (_JET,),
    ".wdt": (_JET,),
    ".cdt": (_JET,),
    ".cmt": (_JET,),
    ".pdt": (PDT_HEAD.to_bytes(2, "little"), EXP_SEG_PDT_HEAD.to_bytes(2, "little")),
    ".dat": (DAT_HEAD.to_bytes(2, "little"),),
}


def file_family(path: Path) -> Literal["legacy", "work", "unknown"]:
    """A routing hint only. The selected reader must validate the entire file."""
    signatures = _LEGACY.get(path.suffix.lower())
    if not signatures:
        return "unknown"
    with path.open("rb") as stream:
        head = stream.read(64)
    if head.startswith(signatures):
        return "legacy"
    if head.startswith(b"PK\x03\x04") or head.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"{"):
        return "work"
    return "unknown"
