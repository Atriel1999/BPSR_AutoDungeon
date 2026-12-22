"""Check the signature of a downloaded update (ECDSA P-256 / SHA-256).

The bundled python has no crypto package, so the check is done here with plain integers.
Only verifying: nothing secret is involved. The matching private keys stay on the maintainers' PCs
(tools/sign signs a release file and writes the .sig next to it).

.sig file = 4 lines: MAGIC / version / sha256 hex of the file / base64 of r||s over "MAGIC\\nversion\\nhash".
"""

import base64
import hashlib
from typing import Optional, Tuple

MAGIC = "BPSR-AUTODUNGEON-UPDATE"
# An update signed with either key is accepted (the second one since 0.2.4).
PUBLIC_KEYS = (
    (int("053c624cdc6f23395073581be4ee20a71308bfc72eb9a6463b96311354853db0", 16),       # shared with the toolkit
     int("9da1030396d873af7c22dffeef55145633262a11c656f40d39b7e14a23262bf8", 16)),
    (int("567a9c390a09255e43e8819470e5aea0bb28ac40e7364d041cac2f87107dce1b", 16),       # AutoDungeon only
     int("71c3abbf6440084e0c82d9e73622c02cff7f6a293a974954ae73623f258dc2d3", 16)),
)

# NIST P-256
_P = 0xffffffff00000001000000000000000000000000ffffffffffffffffffffffff
_A = _P - 3
_N = 0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551
_G = (0x6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296,
      0x4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5)


def _add(p1, p2):
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2:
        if (y1 + y2) % _P == 0:
            return None
        lam = (3 * x1 * x1 + _A) * pow(2 * y1, -1, _P) % _P
    else:
        lam = (y2 - y1) * pow(x2 - x1, -1, _P) % _P
    x3 = (lam * lam - x1 - x2) % _P
    return x3, (lam * (x1 - x3) - y1) % _P


def _mul(k, pt):
    out = None
    while k:
        if k & 1:
            out = _add(out, pt)
        pt = _add(pt, pt)
        k >>= 1
    return out


def verify_message(msg: bytes, sig: bytes) -> bool:
    """True when the signature was made with one of PUBLIC_KEYS."""
    if len(sig) != 64:
        return False
    r = int.from_bytes(sig[:32], "big")
    s = int.from_bytes(sig[32:], "big")
    if not (1 <= r < _N and 1 <= s < _N):
        return False
    e = int.from_bytes(hashlib.sha256(msg).digest(), "big")
    w = pow(s, -1, _N)
    base = _mul(e * w % _N, _G)
    for pub in PUBLIC_KEYS:
        pt = _add(base, _mul(r * w % _N, pub))
        if pt is not None and pt[0] % _N == r:
            return True
    return False


def check(data: bytes, sig_text: str) -> Tuple[bool, Optional[str], str]:
    """(맞는가, 서명에 적힌 버전, 틀렸으면 이유)."""
    lines = sig_text.strip().splitlines()
    if len(lines) != 4 or lines[0].strip() != MAGIC:
        return False, None, "서명 파일 형식이 아닙니다"
    version, digest = lines[1].strip(), lines[2].strip().lower()
    if hashlib.sha256(data).hexdigest() != digest:
        return False, version, "파일이 서명과 다릅니다"
    try:
        sig = base64.b64decode(lines[3].strip(), validate=True)
    except ValueError:
        return False, version, "서명을 읽지 못했습니다"
    msg = f"{MAGIC}\n{version}\n{digest}".encode("utf-8")
    if not verify_message(msg, sig):
        return False, version, "서명이 맞지 않습니다"
    return True, version, ""
