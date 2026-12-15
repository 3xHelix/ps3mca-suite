"""Test-only LZARI encoder, to make .max files for the tests (the app only reads them). Written from Okumura's
description for this project's research notes; naive match search, fine for small test saves."""
from ps3mca.formats.lzari import F, N, Q1, Q2, Q3, Q4, THRESHOLD as TH, _Model


def lzari(data):
    """Encoder. Naive O(n*N) match search: replace with hash chains for real use."""
    m = _Model()
    bits = []
    low, high, shifts = 0, Q4, 0

    def emit(b):
        nonlocal shifts
        bits.append(b)
        bits.extend([b ^ 1] * shifts)
        shifts = 0

    def narrow(lo_c, hi_c, total):
        nonlocal low, high, shifts
        rng = high - low
        high = low + rng * hi_c // total
        low = low + rng * lo_c // total
        while True:
            if high <= Q2:
                emit(0)
            elif low >= Q2:
                emit(1); low -= Q2; high -= Q2
            elif low >= Q1 and high <= Q3:
                shifts += 1; low -= Q1; high -= Q1
            else:
                break
            low *= 2; high *= 2

    def put_char(c):
        sym = m.char_to_sym[c]
        narrow(m.cum[sym], m.cum[sym - 1], m.cum[0])
        m.update(sym)

    buf = b" " * (N - F) + bytes(data)       # virtual leading spaces, as in the ring
    pos, end = N - F, len(buf)
    while pos < end:
        best, dist = 0, 0
        lim = min(F, end - pos)
        if lim > TH:
            for cand in range(pos - 1, pos - (N - F) - 1, -1):   # p <= N-F-1
                n = 0
                while n < lim and buf[cand + n] == buf[pos + n]:
                    n += 1
                if n > best:
                    best, dist = n, pos - cand - 1
                    if n == lim:
                        break
        if best > TH:
            put_char(255 - TH + best)
            narrow(m.pos_cum[dist + 1], m.pos_cum[dist], m.pos_cum[0])
            pos += best
        else:
            put_char(buf[pos]); pos += 1
    shifts += 1
    emit(0 if low < Q1 else 1)
    bits.extend([0] * 7)
    out = bytearray()
    for i in range(0, len(bits) - len(bits) % 8, 8):
        v = 0
        for b in bits[i:i + 8]:
            v = v << 1 | b
        out.append(v)
    return bytes(out)
