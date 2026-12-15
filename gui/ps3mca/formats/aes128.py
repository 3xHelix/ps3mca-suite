"""AES-128 on single 16-byte blocks (FIPS-197), only to check the signature of imported PS3 saves (.psv).
Plain and slow; a few blocks per file."""


def _xt(a):
    return ((a << 1) ^ 0x1B) & 0xFF if a & 0x80 else a << 1


def _mul(a, b):
    p = 0
    while b:
        if b & 1:
            p ^= a
        a, b = _xt(a), b >> 1
    return p


def _sbox():
    s, inv = [0] * 256, [0] * 256
    p = q = 1
    while True:                                 # p walks the multiplicative group (x3), q its inverse (/3)
        p = (p ^ _xt(p)) & 0xFF
        q ^= q << 1
        q ^= q << 2
        q ^= q << 4
        q &= 0xFF
        if q & 0x80:
            q ^= 0x09
        x = q ^ ((q << 1) | (q >> 7)) ^ ((q << 2) | (q >> 6)) ^ ((q << 3) | (q >> 5)) ^ ((q << 4) | (q >> 4))
        x = (x ^ 0x63) & 0xFF
        s[p] = x
        if p == 1:
            break
    s[0] = 0x63
    for i, v in enumerate(s):
        inv[v] = i
    return s, inv


SBOX, INV = _sbox()


def _keys(key):
    w = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    rc = 1
    for i in range(4, 44):
        t = list(w[i - 1])
        if i % 4 == 0:
            t = [SBOX[b] for b in t[1:] + t[:1]]
            t[0] ^= rc
            rc = _xt(rc)
        w.append([a ^ b for a, b in zip(w[i - 4], t)])
    return [sum(w[4 * r:4 * r + 4], []) for r in range(11)]


def _shift(s, d):
    return [s[((i // 4 + d * (i % 4)) % 4) * 4 + i % 4] for i in range(16)]


def _mix(s, m):
    out = []
    for c in range(4):
        col = s[4 * c:4 * c + 4]
        for r in range(4):
            v = 0
            for k in range(4):
                v ^= _mul(col[k], m[(k - r) % 4])
            out.append(v)
    return out


def encrypt(key, block):
    ks = _keys(key)
    s = [a ^ b for a, b in zip(block, ks[0])]
    for r in range(1, 11):
        s = _shift([SBOX[b] for b in s], 1)
        if r != 10:
            s = _mix(s, (2, 3, 1, 1))
        s = [a ^ b for a, b in zip(s, ks[r])]
    return bytes(s)


def decrypt(key, block):
    ks = _keys(key)
    s = [a ^ b for a, b in zip(block, ks[10])]
    for r in range(9, -1, -1):
        s = [INV[b] for b in _shift(s, -1)]
        s = [a ^ b for a, b in zip(s, ks[r])]
        if r:
            s = _mix(s, (14, 11, 13, 9))
    return bytes(s)
