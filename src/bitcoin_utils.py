import hashlib

from ecdsa import SECP256k1, SigningKey

SECP256K1_ORDER = SECP256k1.order

BASE58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
BECH32_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _hash160(data: bytes) -> bytes:
    return hashlib.new("ripemd160", hashlib.sha256(data).digest()).digest()


# --- Base58 ---


def _base58_encode(data: bytes) -> str:
    num = int.from_bytes(data, "big")
    result = ""
    while num > 0:
        num, rem = divmod(num, 58)
        result = BASE58_ALPHABET[rem] + result
    for byte in data:
        if byte == 0:
            result = "1" + result
        else:
            break
    return result


def _base58_decode(s: str) -> bytes:
    num = 0
    for char in s:
        num = num * 58 + BASE58_ALPHABET.index(char)
    pad = 0
    for char in s:
        if char == "1":
            pad += 1
        else:
            break
    result = num.to_bytes((num.bit_length() + 7) // 8, "big") if num > 0 else b""
    return b"\x00" * pad + result


def _base58check_encode(version: bytes, payload: bytes) -> str:
    data = version + payload
    checksum = hashlib.sha256(hashlib.sha256(data).digest()).digest()[:4]
    return _base58_encode(data + checksum)


# --- Bech32 ---


def _bech32_polymod(values):
    gen = [0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3]
    chk = 1
    for v in values:
        b = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i in range(5):
            chk ^= gen[i] if ((b >> i) & 1) else 0
    return chk


def _bech32_hrp_expand(hrp):
    return [ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp]


def _convertbits(data, frombits, tobits, pad=True):
    acc, bits, ret, maxv = 0, 0, [], (1 << tobits) - 1
    for value in data:
        acc = (acc << frombits) | value
        bits += frombits
        while bits >= tobits:
            bits -= tobits
            ret.append((acc >> bits) & maxv)
    if pad and bits:
        ret.append((acc << (tobits - bits)) & maxv)
    return ret


def _bech32_encode(hrp, witver, witprog_bytes):
    data5 = [witver] + _convertbits(witprog_bytes, 8, 5)
    values = _bech32_hrp_expand(hrp) + data5
    polymod = _bech32_polymod(values + [0] * 6) ^ 1
    checksum = [(polymod >> 5 * (5 - i)) & 31 for i in range(6)]
    return hrp + "1" + "".join(BECH32_CHARSET[d] for d in data5 + checksum)


def _bech32_decode(addr: str):
    addr_lower = addr.lower()
    pos = addr_lower.rfind("1")
    if pos < 1:
        return None, None
    hrp = addr_lower[:pos]
    data_part = addr_lower[pos + 1 :]
    try:
        data = [BECH32_CHARSET.index(c) for c in data_part]
    except ValueError:
        return None, None
    if _bech32_polymod(_bech32_hrp_expand(hrp) + data) != 1:
        return None, None
    decoded = data[:-6]
    if len(decoded) < 1:
        return None, None
    witver = decoded[0]
    witprog = _convertbits(decoded[1:], 5, 8, pad=False)
    if witprog is None or len(witprog) < 2 or len(witprog) > 40:
        return None, None
    return witver, bytes(witprog)


# --- EC key derivation ---


def _pubkey_bytes(private_key_int: int):
    sk = SigningKey.from_secret_exponent(private_key_int, curve=SECP256k1)
    vk = sk.get_verifying_key()
    x = vk.pubkey.point.x()
    y = vk.pubkey.point.y()
    x_bytes = x.to_bytes(32, "big")
    compressed = (b"\x02" if y % 2 == 0 else b"\x03") + x_bytes
    uncompressed = b"\x04" + x_bytes + y.to_bytes(32, "big")
    return compressed, uncompressed


# --- Address operations ---


def classify_address(address: str) -> str | None:
    if address.startswith("1"):
        return "p2pkh"
    if address.startswith("3"):
        return "p2sh"
    if address.lower().startswith("bc1q"):
        return "bech32"
    if address.lower().startswith("bc1p"):
        return "bech32m"
    return None


def validate_bitcoin_address(address: str) -> bool:
    addr_type = classify_address(address)
    if addr_type is None:
        return False
    if addr_type in ("p2pkh", "p2sh"):
        try:
            decoded = _base58_decode(address)
            if len(decoded) != 25:
                return False
            payload, checksum = decoded[:-4], decoded[-4:]
            expected = hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
            return checksum == expected
        except Exception:
            return False
    if addr_type in ("bech32", "bech32m"):
        witver, witprog = _bech32_decode(address)
        if witprog is None:
            return False
        if addr_type == "bech32":
            return witver == 0 and len(witprog) == 20
        return len(witprog) in (20, 32)
    return False


def is_searchable_address(address: str) -> bool:
    """True only for address types this tool can actually brute-force (i.e. those
    that resolve to a hash160 of a secp256k1 key hash). Taproot (bc1p) and other
    bech32m outputs are valid addresses but cannot be found by a hash160 search."""
    return decode_address_hash160(address) is not None


def decode_address_hash160(address: str) -> bytes | None:
    addr_type = classify_address(address)
    if addr_type in ("p2pkh", "p2sh"):
        decoded = _base58_decode(address)
        if len(decoded) == 25:
            return decoded[1:21]
        return None
    if addr_type == "bech32":
        _, witprog = _bech32_decode(address)
        return witprog
    return None


def derive_hash160s(private_key_int: int) -> tuple[bytes, bytes]:
    compressed, uncompressed = _pubkey_bytes(private_key_int)
    return _hash160(compressed), _hash160(uncompressed)


def derive_script_hash(h160_compressed: bytes) -> bytes:
    return _hash160(b"\x00\x14" + h160_compressed)


def private_key_to_addresses(private_key_int: int) -> dict:
    compressed, uncompressed = _pubkey_bytes(private_key_int)
    h160_c = _hash160(compressed)
    h160_u = _hash160(uncompressed)

    return {
        "p2pkh_compressed": _base58check_encode(b"\x00", h160_c),
        "p2pkh_uncompressed": _base58check_encode(b"\x00", h160_u),
        "p2sh_p2wpkh": _base58check_encode(b"\x05", _hash160(b"\x00\x14" + h160_c)),
        "p2wpkh": _bech32_encode("bc", 0, list(h160_c)),
    }


def categorize_targets(wallets: list[str]) -> tuple[set[bytes], set[bytes], set[bytes]]:
    compressed_targets = set()
    uncompressed_targets = set()
    script_targets = set()

    for addr in wallets:
        h160 = decode_address_hash160(addr)
        if h160 is None:
            continue
        atype = classify_address(addr)
        if atype == "p2pkh":
            compressed_targets.add(h160)
            uncompressed_targets.add(h160)
        elif atype == "bech32":
            compressed_targets.add(h160)
        elif atype == "p2sh":
            script_targets.add(h160)

    return compressed_targets, uncompressed_targets, script_targets
