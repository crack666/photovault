"""Eine kurze Adresse als QR-Code (SVG), ohne fremden Dienst und ohne Zusatzpaket.

Nur, was gebraucht wird: Byte-Modus, Fehlerkorrektur L, Version 1 bis 5 (bis 106
Zeichen). Dort besteht der Code aus einem einzigen Block, das Verschraenken der
Bloecke entfaellt.
"""
from __future__ import annotations

#: Version -> (Datenbytes, Korrekturbytes)
_SIZES = {1: (19, 7), 2: (34, 10), 3: (55, 15), 4: (80, 20), 5: (108, 26)}

_EXP = [1] * 512
for _i in range(1, 512):
    _v = _EXP[_i - 1] << 1
    _EXP[_i] = _v ^ 0x11D if _v & 0x100 else _v
_LOG = {_EXP[i]: i for i in range(255)}


def _mul(a: int, b: int) -> int:
    return _EXP[_LOG[a] + _LOG[b]] if a and b else 0


def _ecc(data: list[int], n: int) -> list[int]:
    gen = [1]
    for i in range(n):
        nxt = [*gen, 0]
        for j, c in enumerate(gen):
            nxt[j + 1] ^= _mul(c, _EXP[i])
        gen = nxt
    rest = data + [0] * n
    for i in range(len(data)):
        factor = rest[i]
        for j, c in enumerate(gen):
            rest[i + j] ^= _mul(c, factor)
    return rest[-n:]


def _codewords(raw: bytes, version: int) -> list[int]:
    n_data, n_ecc = _SIZES[version]
    bits = f"0100{len(raw):08b}" + "".join(f"{b:08b}" for b in raw)
    bits += "0" * min(4, n_data * 8 - len(bits))
    bits += "0" * (-len(bits) % 8)
    data = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    data += [0xEC, 0x11] * n_data
    data = data[:n_data]
    return data + _ecc(data, n_ecc)


_MASKS = (
    lambda r, c: (r + c) % 2 == 0, lambda r, c: r % 2 == 0, lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0, lambda r, c: (r // 2 + c // 3) % 2 == 0,
    lambda r, c: r * c % 2 + r * c % 3 == 0, lambda r, c: (r * c % 2 + r * c % 3) % 2 == 0,
    lambda r, c: ((r + c) % 2 + r * c % 3) % 2 == 0,
)


def _format_bits(mask: int) -> int:
    value = 0b01 << 3 | mask        # 01 = Stufe L
    rest = value << 10
    for i in range(14, 9, -1):
        if rest >> i & 1:
            rest ^= 0x537 << (i - 10)
    return (value << 10 | rest) ^ 0x5412


def _penalty(m: list[list[int]]) -> int:
    n = len(m)
    score = 0
    for lines in (m, [list(col) for col in zip(*m, strict=True)]):
        for line in lines:
            run = 1
            for i in range(1, n + 1):
                if i < n and line[i] == line[i - 1]:
                    run += 1
                    continue
                if run >= 5:
                    score += run - 2
                run = 1
            text = "".join(map(str, line))
            for pat in ("10111010000", "00001011101"):
                score += 40 * sum(text.startswith(pat, i) for i in range(n - 10))
    score += 3 * sum(m[r][c] == m[r][c + 1] == m[r + 1][c] == m[r + 1][c + 1]
                     for r in range(n - 1) for c in range(n - 1))
    dark = sum(map(sum, m)) * 100 / n ** 2
    return score + 10 * int(abs(dark - 50) / 5)


def matrix(text: str) -> list[list[int]]:
    raw = text.encode("utf-8")
    version = next((v for v, (n, _) in _SIZES.items() if len(raw) + 2 <= n), None)
    if version is None:
        raise ValueError("zu lang fuer diesen QR-Code")
    n = 17 + 4 * version
    base: list[list[int | None]] = [[None] * n for _ in range(n)]

    def square(row: int, col: int, radius: int, rings: tuple[int, ...]) -> None:
        for r in range(-radius, radius + 1):
            for c in range(-radius, radius + 1):
                if 0 <= row + r < n and 0 <= col + c < n:
                    base[row + r][col + c] = rings[max(abs(r), abs(c))]

    for row, col in ((3, 3), (3, n - 4), (n - 4, 3)):
        square(row, col, 4, (1, 1, 0, 1, 0))
    if version > 1:
        square(n - 7, n - 7, 2, (1, 0, 1))
    for i in range(8, n - 8):
        base[6][i] = base[i][6] = 1 - i % 2

    # Zwei Kopien der Formatangabe, vom niedrigsten Bit an.
    first = [(i, 8) for i in (0, 1, 2, 3, 4, 5, 7, 8)] + [(8, i) for i in (7, 5, 4, 3, 2, 1, 0)]
    second = [(8, n - 1 - i) for i in range(8)] + [(n - 7 + i, 8) for i in range(7)]
    for r, c in first + second:
        base[r][c] = 0
    base[n - 8][8] = 1

    bits = "".join(f"{b:08b}" for b in _codewords(raw, version))
    cells = []
    col, up = n - 1, True
    while col > 0:
        if col == 6:
            col -= 1
        for r in (range(n - 1, -1, -1) if up else range(n)):
            cells += [(r, c) for c in (col, col - 1) if base[r][c] is None]
        col, up = col - 2, not up

    best: tuple[int, list[list[int]]] | None = None
    for mask, rule in enumerate(_MASKS):
        m = [[v or 0 for v in row] for row in base]
        for i, (r, c) in enumerate(cells):
            m[r][c] = (int(bits[i]) if i < len(bits) else 0) ^ rule(r, c)
        fmt = _format_bits(mask)
        for i in range(15):
            for r, c in (first[i], second[i]):
                m[r][c] = fmt >> i & 1
        score = _penalty(m)
        if best is None or score < best[0]:
            best = (score, m)
    assert best is not None
    return best[1]


def svg(text: str) -> str:
    m = matrix(text)
    size = len(m) + 8       # vier Felder Rand, sonst findet die Kamera ihn nicht
    path = "".join(f"M{c + 4} {r + 4}h1v1h-1z" for r, row in enumerate(m) for c, v in enumerate(row) if v)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" shape-rendering="crispEdges" '
            f'role="img" aria-label="QR-Code"><path fill="#fff" d="M0 0h{size}v{size}H0z"/><path d="{path}"/></svg>')
