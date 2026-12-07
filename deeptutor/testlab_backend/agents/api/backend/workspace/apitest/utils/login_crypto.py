# -*- coding: utf-8 -*-
"""RSA-OAEP-256 helpers for encrypted-password login tests.

Pure standard-library implementation; never logs plaintext passwords.
"""
import base64
import hashlib
import os


def _der_element(data: bytes, expected_tag: int) -> tuple[bytes, bytes]:
    if len(data) < 2 or data[0] != expected_tag:
        raise ValueError("Invalid DER element or unexpected tag")
    first = data[1]
    offset = 2
    if first & 0x80:
        length_bytes = first & 0x7F
        if not 1 <= length_bytes <= 4 or len(data) < offset + length_bytes:
            raise ValueError("Invalid DER length")
        if data[offset] == 0:
            raise ValueError("Non-minimal DER length")
        length = int.from_bytes(data[offset:offset + length_bytes], "big")
        offset += length_bytes
    else:
        length = first
    end = offset + length
    if length < 128 and first & 0x80:
        raise ValueError("Non-minimal DER length")
    if end != len(data) and expected_tag == 0x30 and len(data) == end:
        raise ValueError("Invalid DER sequence length")
    if end > len(data):
        raise ValueError("Truncated DER value")
    return data[offset:end], data[end:]


def rsa_public_numbers_from_spki(public_key_b64: str) -> tuple[int, int]:
    """Validate a Base64 SPKI RSA public key and return (modulus, exponent)."""
    der = base64.b64decode(public_key_b64, validate=True)
    spki, trailing = _der_element(der, 0x30)
    if trailing:
        raise ValueError("Trailing data after SPKI")
    algorithm, spki_rest = _der_element(spki, 0x30)
    oid, _ = _der_element(algorithm, 0x06)
    if oid != bytes.fromhex("2a864886f70d010101"):
        raise ValueError("SPKI algorithm is not rsaEncryption")
    bit_string, spki_trailing = _der_element(spki_rest, 0x03)
    if spki_trailing or not bit_string or bit_string[0] != 0:
        raise ValueError("Invalid SPKI public-key bit string")
    rsa_key = bit_string[1:]
    rsa_body, rsa_trailing = _der_element(rsa_key, 0x30)
    if rsa_trailing:
        raise ValueError("Trailing data after RSA public key")
    modulus_der, exponent_rest = _der_element(rsa_body, 0x02)
    exponent_der, rsa_body_trailing = _der_element(exponent_rest, 0x02)
    if rsa_body_trailing or not modulus_der or not exponent_der:
        raise ValueError("Invalid RSA public numbers")
    if modulus_der[0] & 0x80 or exponent_der[0] & 0x80:
        raise ValueError("Negative RSA public number")
    modulus = int.from_bytes(modulus_der, "big")
    exponent = int.from_bytes(exponent_der, "big")
    if modulus.bit_length() < 1024 or exponent < 3 or exponent % 2 == 0:
        raise ValueError("Invalid RSA key size or exponent")
    return modulus, exponent


def _mgf1_sha256(seed: bytes, length: int) -> bytes:
    return b"".join(
        hashlib.sha256(seed + counter.to_bytes(4, "big")).digest()
        for counter in range((length + 31) // 32)
    )[:length]


def rsa_oaep_256_encrypt(public_key_b64: str, plaintext: str) -> str:
    """Encrypt a UTF-8 password using RSA-OAEP-SHA256, returning Base64."""
    if not isinstance(plaintext, str):
        raise TypeError("Password must be a string")
    modulus, exponent = rsa_public_numbers_from_spki(public_key_b64)
    size = (modulus.bit_length() + 7) // 8
    message = plaintext.encode("utf-8")
    if len(message) > size - 66:
        raise ValueError("Password is too long for RSA-OAEP-256")
    label_hash = hashlib.sha256(b"").digest()
    padding_length = size - len(message) - 66
    data_block = label_hash + bytes(padding_length) + b"\x01" + message
    seed = os.urandom(32)
    assert len(data_block) == size - 33
    masked_data_block = bytes(
        a ^ b for a, b in zip(data_block, _mgf1_sha256(seed, size - 33))
    )
    masked_seed = bytes(
        a ^ b for a, b in zip(seed, _mgf1_sha256(masked_data_block, 32))
    )
    encoded = b"\x00" + masked_seed + masked_data_block
    encrypted = pow(int.from_bytes(encoded, "big"), exponent, modulus)
    return base64.b64encode(encrypted.to_bytes(size, "big")).decode("ascii")
