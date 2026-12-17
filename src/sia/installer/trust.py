"""The identity every release must carry: Sia's own signing certificate, pinned in the code.

The trust anchor is *this file*, which is already on the machine and was authenticated when Sia was
installed. It is never fetched together with the release it is meant to judge: a release that could
bring its own key could be anything. Only the **public** certificate is here.

It is the certificate named "Sia Signing" (``app/scripts/create_signing_identity.sh``), the one
macOS ties users' permissions to, so there is one identity to protect and never a second to create.
Its SHA-1 is ``app/signing-leaf.txt``, and a test fails if the two ever differ.
"""

from __future__ import annotations

from typing import ClassVar

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, rsa

PublicKey = rsa.RSAPublicKey | ec.EllipticCurvePublicKey


class ReleaseTrust:
    """The pinned certificate and what is derived from it."""

    CERTIFICATE: ClassVar[str] = """-----BEGIN CERTIFICATE-----
MIIC5zCCAc+gAwIBAgIJAI/D0ov9GgV4MA0GCSqGSIb3DQEBCwUAMBYxFDASBgNV
BAMMC1NpYSBTaWduaW5nMB4XDTI2MTIxNzIwMjk1OFoXDTM2MTIxNDIwMjk1OFow
FjEUMBIGA1UEAwwLU2lhIFNpZ25pbmcwggEiMA0GCSqGSIb3DQEBAQUAA4IBDwAw
ggEKAoIBAQDSJo7IwiTrcXSisWr8YOGtX/P/462kIOxkonZiZtbSD8JWR7gc4SDB
GfY/mt/kiCaAhy8+nQwgtbVnrc9BrYctd5rIycgeOLFvVb/rWZmZs3qrS+1JxWEZ
zs0A7iUQAG+Sw+EsqM9azi3Nj8YcCyfWjPVlbNZI0fpyClhNw2nyzl8uRjXhPBS4
+xzY5hqtYmS2HHsJFW5IbGuBKRAKeCZuNekyprC0k7ZJ9VyHFdsGtqik8+F4mMtD
Qqc7qSRCa3oEOYyygsBz/h1GJ04UdJoczfyHnRsrHoqAS+IaR6v1JR2mk5Hn1uAZ
XqAvAOGuqLPJUX/znWaP6wB73Sn6DKx7AgMBAAGjODA2MAwGA1UdEwEB/wQCMAAw
DgYDVR0PAQH/BAQDAgeAMBYGA1UdJQEB/wQMMAoGCCsGAQUFBwMDMA0GCSqGSIb3
DQEBCwUAA4IBAQAKrEEOyArgHD4KXbwr7fLK189bpvqsOJ7sptbry+2CAV+w4KL2
d8bipqiLFd2F3jCehhm3XKY2vKYIS6UantM0UUyATkcf6gH9AyNPFOjnyKERAPEU
Hhg2oINPdII/rki2scmCeYuUYF1f9NpMXF6E2CbRwT1eDXjVFnjrfoYxxBUIzagH
EngQO3NDooyo5y4mxaUTx5L8U++Y295hE1v4Xm6qvfi4vM00e2npYnBnBeRxa49W
7HXTW6LjNsC/gyGUnQ9Uqcc05Qz2Eij8h++0BSSO2K4iJCBbZ/pA4w1lgIqdEOsT
gveJsIAU6lOd4CzN2mp9D2m4yBCK6LCckVIR
-----END CERTIFICATE-----
"""

    @classmethod
    def certificate(cls) -> x509.Certificate:
        """The pinned certificate."""
        return x509.load_pem_x509_certificate(cls.CERTIFICATE.strip().encode())

    @classmethod
    def public_key(cls) -> PublicKey:
        """The key a release's signature must verify with."""
        key = cls.certificate().public_key()
        if not isinstance(key, rsa.RSAPublicKey | ec.EllipticCurvePublicKey):
            raise TypeError("the pinned certificate holds a key of an unsupported kind")
        return key

    @classmethod
    def leaf_hash(cls) -> str:
        """The certificate's SHA-1 in capitals: what ``codesign`` calls ``certificate leaf``."""
        return cls.certificate().fingerprint(hashes.SHA1()).hex().upper()
