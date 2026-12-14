"""A small pure-Python BLAKE3 (regular mode, 32-byte output).

The project is stdlib-only, and Cloudflare Pages Direct Upload hashes assets with BLAKE3.
This is the regular hash mode only; keyed hashing and derive_key are included because they
share all the code (the official vectors cover them too) but the publisher uses the regular
mode. There is no XOF output beyond the first 32 bytes.

Specification: https://github.com/BLAKE3-team/BLAKE3 (reference_impl/reference_impl.rs).
Only the first 32 bytes are returned; for that length the root output block counter is 0,
so no XOF loop is needed.
"""

__all__ = ["blake3", "blake3_hex"]

# BLAKE3 IV is the SHA-256 initial state.
IV = (
    0x6A09E667, 0xBB67AE85, 0x3C6EF372, 0xA54FF53A,
    0x510E527F, 0x9B05688C, 0x1F83D9AB, 0x5BE0CD19,
)

MSG_PERMUTATION = (2, 6, 3, 10, 7, 0, 4, 13, 1, 11, 12, 5, 9, 14, 15, 8)

CHUNK_START = 1 << 0
CHUNK_END = 1 << 1
PARENT = 1 << 2
ROOT = 1 << 3
KEYED_HASH = 1 << 4
DERIVE_KEY_CONTEXT = 1 << 5
DERIVE_KEY_MATERIAL = 1 << 6

BLOCK_LEN = 64
CHUNK_LEN = 1024

_MASK = 0xFFFFFFFF


def _rotr(x, n):
    return ((x >> n) | (x << (32 - n))) & _MASK


def _g(state, a, b, c, d, mx, my):
    state[a] = (state[a] + state[b] + mx) & _MASK
    state[d] = _rotr(state[d] ^ state[a], 16)
    state[c] = (state[c] + state[d]) & _MASK
    state[b] = _rotr(state[b] ^ state[c], 12)
    state[a] = (state[a] + state[b] + my) & _MASK
    state[d] = _rotr(state[d] ^ state[a], 8)
    state[c] = (state[c] + state[d]) & _MASK
    state[b] = _rotr(state[b] ^ state[c], 7)


def _round(state, m):
    _g(state, 0, 4, 8, 12, m[0], m[1])
    _g(state, 1, 5, 9, 13, m[2], m[3])
    _g(state, 2, 6, 10, 14, m[4], m[5])
    _g(state, 3, 7, 11, 15, m[6], m[7])
    _g(state, 0, 5, 10, 15, m[8], m[9])
    _g(state, 1, 6, 11, 12, m[10], m[11])
    _g(state, 2, 7, 8, 13, m[12], m[13])
    _g(state, 3, 4, 9, 14, m[14], m[15])


def _compress(cv, block_words, counter, block_len, flags):
    """The 16-word output of one compression. The first 8 words are the chaining value."""
    state = list(cv) + [IV[0], IV[1], IV[2], IV[3],
                        counter & _MASK, (counter >> 32) & _MASK, block_len, flags]
    m = list(block_words)
    for i in range(7):
        _round(state, m)
        if i != 6:
            m = [m[j] for j in MSG_PERMUTATION]
    for i in range(8):
        state[i] ^= state[i + 8]
        state[i + 8] ^= cv[i]
    return state


def _words(data):
    """Little-endian 32-bit words from up to 64 bytes, zero padded."""
    return [int.from_bytes(data[i:i + 4].ljust(4, b"\0"), "little") for i in range(0, 64, 4)]


def _chunk_output(chunk, chunk_counter, key_words, base_flags, is_root=False):
    """Full 16-word output of one chunk (the last block carries CHUNK_END, and ROOT only
    when this chunk is itself the root: intermediate blocks must not see ROOT)."""
    nblocks = max(1, (len(chunk) + BLOCK_LEN - 1) // BLOCK_LEN)
    cv = list(key_words)
    out = None
    for i in range(nblocks):
        block = chunk[i * BLOCK_LEN:(i + 1) * BLOCK_LEN]
        flags = base_flags
        if i == 0:
            flags |= CHUNK_START
        if i == nblocks - 1:
            flags |= CHUNK_END
            if is_root:
                flags |= ROOT
        out = _compress(cv, _words(block), chunk_counter, len(block), flags)
        if i != nblocks - 1:
            cv = out[:8]
    return out


def _parent_output(left_cv, right_cv, key_words, base_flags):
    block = left_cv + right_cv
    return _compress(key_words, block, 0, BLOCK_LEN, base_flags | PARENT)


def _subtree_cv(chunks, start, key_words, base_flags):
    """Chaining value of a subtree that is not the root."""
    n = len(chunks)
    if n == 1:
        return _chunk_output(chunks[0], start, key_words, base_flags)[:8]
    left_n = 1 << ((n - 1).bit_length() - 1)      # largest power of two < n
    left = _subtree_cv(chunks[:left_n], start, key_words, base_flags)
    right = _subtree_cv(chunks[left_n:], start + left_n, key_words, base_flags)
    return _parent_output(left, right, key_words, base_flags)[:8]


def _root_output(chunks, key_words, base_flags):
    if len(chunks) == 1:
        return _chunk_output(chunks[0], 0, key_words, base_flags, is_root=True)
    left_n = 1 << ((len(chunks) - 1).bit_length() - 1)
    left = _subtree_cv(chunks[:left_n], 0, key_words, base_flags)
    right = _subtree_cv(chunks[left_n:], left_n, key_words, base_flags)
    return _parent_output(left, right, key_words, base_flags | ROOT)


def _bytes_to_words(data):
    return [int.from_bytes(data[i:i + 4], "little") for i in range(0, len(data), 4)]


def _words_to_bytes(words):
    return b"".join(w.to_bytes(4, "little") for w in words)


def blake3(data, *, key=None, derive_key_context=None):
    """Return the first 32 bytes of the BLAKE3 hash of `data`.

    `key` is a 32-byte keyed-hash key; `derive_key_context` is the context string for
    derive_key mode. They are mutually exclusive; regular mode is the default.
    """
    data = bytes(data)
    if key is not None and derive_key_context is not None:
        raise ValueError("key and derive_key_context are mutually exclusive")
    if key is not None:
        if len(key) != 32:
            raise ValueError("key must be 32 bytes")
        key_words, base_flags = _bytes_to_words(key), KEYED_HASH
    elif derive_key_context is not None:
        context = derive_key_context.encode("utf-8") if isinstance(derive_key_context, str) else bytes(derive_key_context)
        context_chunks = [context[i:i + CHUNK_LEN] for i in range(0, len(context), CHUNK_LEN)] or [b""]
        context_key = _words_to_bytes(_root_output(context_chunks, IV, DERIVE_KEY_CONTEXT)[:8])
        key_words, base_flags = _bytes_to_words(context_key), DERIVE_KEY_MATERIAL
    else:
        key_words, base_flags = IV, 0
    chunks = [data[i:i + CHUNK_LEN] for i in range(0, len(data), CHUNK_LEN)] or [b""]
    return _words_to_bytes(_root_output(chunks, key_words, base_flags)[:8])


def blake3_hex(data, **kwargs):
    return blake3(data, **kwargs).hex()
