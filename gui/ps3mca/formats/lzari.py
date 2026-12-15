"""LZARI decompression (Haruhiko Okumura, 1989), as Action Replay Max saves (.max) use it.

Written from the description of the algorithm (ring of 4096 bytes first filled with spaces, matches of 3 to 60
bytes, an adaptive arithmetic coder of 15 bits for characters and a fixed one for positions). Sources: Okumura's
LZARI.C ("use, distribute, and modify this program freely"), mymc by Ross Ridge (public domain)."""

N, F, THRESHOLD = 4096, 60, 2
N_CHAR = 256 - THRESHOLD + F            # 314: 256 bytes, then match lengths 3..60
M = 15
Q1, Q2, Q3, Q4 = 1 << M, 2 << M, 3 << M, 4 << M
MAX_CUM = Q1 - 1


class LzariError(ValueError):
    pass


class _Model:
    def __init__(self):
        self.char_to_sym = [0] * N_CHAR
        self.sym_to_char = [0] * (N_CHAR + 1)
        self.freq = [0] * (N_CHAR + 1)
        self.cum = [0] * (N_CHAR + 1)
        for sym in range(N_CHAR, 0, -1):
            ch = sym - 1
            self.char_to_sym[ch] = sym
            self.sym_to_char[sym] = ch
            self.freq[sym] = 1
            self.cum[sym - 1] = self.cum[sym] + 1
        self.pos_cum = [0] * (N + 1)
        for i in range(N, 0, -1):
            self.pos_cum[i - 1] = self.pos_cum[i] + 10000 // (i + 200)

    def update(self, sym):
        freq, cum = self.freq, self.cum
        if cum[0] >= MAX_CUM:
            c = 0
            for i in range(N_CHAR, 0, -1):
                cum[i] = c
                freq[i] = (freq[i] + 1) >> 1
                c += freq[i]
            cum[0] = c
        i = sym
        while freq[i] == freq[i - 1]:
            i -= 1
        if i < sym:
            a, b = self.sym_to_char[i], self.sym_to_char[sym]
            self.sym_to_char[i], self.sym_to_char[sym] = b, a
            self.char_to_sym[a], self.char_to_sym[b] = sym, i
        freq[i] += 1
        for k in range(i):
            cum[k] += 1


def decode(src, out_len, limit=256 << 20):
    """The out_len bytes coded in src. Reads zero bits past the end, as the coder looks ahead (real files need
    it). LzariError when the stream cannot be what it claims."""
    if not 0 <= out_len <= limit:
        raise LzariError("The stated size is impossible.")
    m = _Model()
    nbits = len(src) * 8
    pos = 0
    slack = 64                          # bits past the end before the stream is called broken

    def bit():
        nonlocal pos
        b = (src[pos >> 3] >> (7 - (pos & 7))) & 1 if pos < nbits else 0
        pos += 1
        return b

    low, high, value = 0, Q4, 0
    for _ in range(M + 2):
        value = 2 * value + bit()

    def narrow(lo_c, hi_c, total):
        nonlocal low, high, value
        rng = high - low
        high = low + rng * hi_c // total
        low = low + rng * lo_c // total
        if high <= low:
            raise LzariError("The compressed data is damaged.")
        while True:
            if low >= Q2:
                value -= Q2
                low -= Q2
                high -= Q2
            elif low >= Q1 and high <= Q3:
                value -= Q1
                low -= Q1
                high -= Q1
            elif high > Q2:
                break
            low *= 2
            high *= 2
            value = 2 * value + bit()

    ring = bytearray(b" " * (N - F) + bytes(F))
    r = N - F
    out = bytearray()
    cum, pcum = m.cum, m.pos_cum
    while len(out) < out_len:
        if pos > nbits + slack:
            raise LzariError("The compressed data ends too early.")
        if not low <= value < high:
            raise LzariError("The compressed data is damaged.")
        x = ((value - low + 1) * cum[0] - 1) // (high - low)
        i, j = 1, N_CHAR
        while i < j:
            k = (i + j) // 2
            if cum[k] > x:
                i = k + 1
            else:
                j = k
        sym = i
        narrow(cum[sym], cum[sym - 1], cum[0])
        c = m.sym_to_char[sym]
        m.update(sym)
        if c < 256:
            out.append(c)
            ring[r] = c
            r = (r + 1) & (N - 1)
            continue
        x = ((value - low + 1) * pcum[0] - 1) // (high - low)
        i, j = 1, N
        while i < j:
            k = (i + j) // 2
            if pcum[k] > x:
                i = k + 1
            else:
                j = k
        p = i - 1
        narrow(pcum[p + 1], pcum[p], pcum[0])
        s = (r - p - 1) & (N - 1)
        for k in range(c - 255 + THRESHOLD):
            ch = ring[(s + k) & (N - 1)]
            out.append(ch)
            ring[r] = ch
            r = (r + 1) & (N - 1)
    return bytes(out[:out_len])
