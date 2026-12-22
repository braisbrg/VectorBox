# VectorBox — Cryptographic Posture, CBOM & PQC Deployment Guide

This document records VectorBox's cryptographic inventory (CBOM), the post-quantum / crypto-agility controls implemented in the application, and reverse-proxy guidelines for production deployments.

## 1. Threat Model & Scope

- **Transit confidentiality (*Harvest Now, Decrypt Later*):** User film libraries, watch histories, session tokens, and API credentials traverse external networks. VectorBox delegates external TLS termination to Vercel (frontend) and Cloudflare Tunnel or a self-hosted reverse proxy (backend), targeting **TLS 1.3 hybrid key exchange (`X25519MLKEM768`)**.
- **Authentication & session agility:** Classic asymmetric signatures (`RS256`, `ES256`, `EdDSA`) will eventually migrate toward NIST PQC signatures (`ML-DSA`, FIPS 204). VectorBox decouples JWKS key resolution and allowed JWT algorithms from hardcoded RSA assumptions so Clerk key/algorithm rotations require only configuration changes.
- **Symmetric resilience:** Symmetric primitives (`HMAC-SHA256`, `AES-256`, `ChaCha20-Poly1305`, `SHA-256`) retain ≥ 128-bit post-quantum security margins at 256-bit key/digest sizes.

---

## 2. Cryptographic Bill of Materials (CBOM)

| Asset / Flow | Mechanism & Algorithm | Quantum Posture | Rotation / Upgrade Path |
| :--- | :--- | :--- | :--- |
| **External TLS ingress** | TLS 1.3 via Vercel / Cloudflare Tunnel / reverse proxy | Protected against HNDL when `X25519MLKEM768` is enabled; Cloudflare MTCs planned 2027 | Managed by edge proxy; see §3 for self-hosted proxy config |
| **User authentication (Clerk JWT / JWKS)** | `PyJWT` + `jwt.PyJWK(key)` verified against `CLERK_JWKS_URL`, `CLERK_ISSUER` pinned, `CLERK_JWT_ALGORITHMS` allowlist (`RS256` default; refuses `none` & `HS*`) | Vulnerable long-term while IdP signs with RSA/EC; crypto-agile ready for `ES256`/`EdDSA`/`ML-DSA` | Automatic `kid` miss refresh (30s rate-limited); add new algorithms via `CLERK_JWT_ALGORITHMS` |
| **Guest session cookie (`vb_anon_session`)** | `itsdangerous.URLSafeTimedSerializer`, `HMAC-SHA256` primary signer (`SHA-1` fallback for live cookies), `HttpOnly`, `SameSite=Strict`, `Secure` in prod, 30d TTL | Symmetric MAC (quantum-resistant at 256 bits) | Zero-downtime rotation via `ANON_SESSION_SECRET` + `ANON_SESSION_SECRET_FALLBACKS` |
| **Outbound HTTPS clients** | `httpx` (OpenSSL via Python 3.11) for Clerk, Groq, TMDB, OMDb, HF, MovieOfTheNight; `curl_cffi` (BoringSSL) for Letterboxd | Inherits system OpenSSL / BoringSSL TLS 1.3 cipher suites | Tracked via Python base image & `requirements.lock` |
| **Internal service traffic** | PostgreSQL 15, Redis 7, Qdrant 1.18 over Docker bridge network (loopback-only host binds in dev) | Local IPC/bridge only when co-located | Require TLS 1.3 / mTLS if DBs are moved off-host |
| **Backups (`scripts/backup_manager.py`)** | Unencrypted `.zip` (`zipfile.ZIP_DEFLATED`) for local operator backups | **Plaintext at rest** locally | Encrypt before off-host storage with ≥ 256-bit symmetric AEAD (`age`, `gpg --symmetric --cipher-algo AES256`, or `restic`); never ZipCrypto or RSA-only |
| **Non-security digests** | `SHA-256` for upload content dedup (`routers/upload.py`); `MD5`/`SHA-1` for Redis cache-key digests (`feed_service.py`, `recommendation_service.py`, `nlp_search.py`) | Cache keys carry no confidentiality or integrity requirement | Already safe; do not reuse MD5/SHA-1 for tokens or signatures |
| **Crypto runtime libraries** | `cryptography==50.0.2`, `PyJWT==2.15.1`, `itsdangerous==2.2.0` (hash-pinned in `backend/requirements.lock`); password hashing delegated to Clerk | Up-to-date primitives; supply chain hash-verified + `pip-audit` gated in CI | Bump via `requirements.txt` + `pip-compile --generate-hashes` |

---

## 3. Reverse Proxy & PQC Deployment Guidelines

### A. Hybrid TLS 1.3 (`X25519MLKEM768`)
- **Cloudflare Tunnel (recommended hybrid deployment):** Cloudflare edges already negotiate `X25519MLKEM768` hybrid TLS 1.3 and are scheduled to roll out post-quantum certificates under *Project Quantum Leap*. Keep `Strict-Transport-Security` enabled (already set by both Next.js and FastAPI).
- **Caddy (≥ 2.10):** Enables `X25519MLKEM768` in TLS 1.3 by default.
- **Nginx (requires OpenSSL ≥ 3.5 LTS):**
  ```nginx
  ssl_protocols TLSv1.3;
  ssl_ecdh_curve X25519MLKEM768:X25519:prime256v1;
  ```

### B. Header Buffer Sizing for Future PQC JWTs
When identity providers adopt PQC signatures (`ML-DSA-65` signatures exceed 3 KB, roughly 10× larger than `RS256`), `Authorization: Bearer ...` headers will exceed small default proxy limits (4 KB–8 KB). Before enabling PQC JWT templates:
- **Nginx:** raise header buffers in the server block:
  ```nginx
  large_client_header_buffers 4 32k;
  ```
- **Uvicorn / Gunicorn:** verify `--h11-max-incomplete-event-size` / proxy header limits accommodate ≥ 16 KB–32 KB authorization headers.

---

## 4. Zero-Downtime Key & Algorithm Rotation Runbooks

### Rotating `vb_anon_session` Signing Secret
1. Move the current `ANON_SESSION_SECRET` (or `SECRET_KEY` if no dedicated override was set) into `ANON_SESSION_SECRET_FALLBACKS`.
2. Generate a new ≥ 32-byte key (`openssl rand -base64 32`) and set it as `ANON_SESSION_SECRET`.
3. Restart `backend` — active guest cookies verify against the fallback list while newly issued/renewed cookies are signed with the new primary key (`HMAC-SHA256`).
4. Remove the retired key from `ANON_SESSION_SECRET_FALLBACKS` after `ANON_SESSION_MAX_AGE` (30 days).

### Migrating Clerk JWT Signing Algorithms
1. During dual-signing transition in Clerk, set `CLERK_JWT_ALGORITHMS=RS256,ES256` (or `EdDSA`, etc.) and restart `backend`.
2. `_resolve_clerk_public_key` resolves keys dynamically by `kid` via `jwt.PyJWK` and automatically refreshes JWKS (30s rate limit). Symmetric `kty="oct"`, `none`, and `HS*` are rejected at config boot and key resolution time.
3. Once legacy tokens expire, remove the retired algorithm from `CLERK_JWT_ALGORITHMS`.
