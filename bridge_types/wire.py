import hashlib
import hmac


def sign(secret: str, method: str, path: str, agent: str, timestamp: str, nonce: str, body: bytes):
    message = "\n".join((method, path, agent, timestamp, nonce, hashlib.sha256(body).hexdigest()))
    return hmac.new(secret.encode("ascii"), message.encode("ascii"), hashlib.sha256).hexdigest()
