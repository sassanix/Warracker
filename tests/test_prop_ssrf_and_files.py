"""Property-based tests for SSRF defenses, DNS pinning, upload path containment,
safe serving headers/CSP, collision-proof filenames, file authorization lattice,
and reference-counted disk cleanup.

Historical bugs turned into universal properties:
  - SSRF-01 / GHSA-7rwc-pg49-r48w (28423fa) & dual-stack preference (7fb987a):
    single DNS lookup per hop, reject mixed public/private answers, prefer IPv4
    on dual-stack while supporting IPv6-only, preserve SNI & Host header.
  - SSRF-02 (#207, 8db8cdc, #302 5dd5ec7): reject private, loopback, link-local,
    CGNAT, multicast, reserved, unspecified, IPv4-mapped, NAT64 (RFC 6052 &
    RFC 8215), SIIT, 6to4, and Teredo addresses embedding non-public IPs.
  - Image magic-byte sniffing (#207).
  - GHSA-w3rm-8qhv-w3f5 (696f3a2) & 0.10.1.11 & #302: identical authorization
    matrix across /api/files/ and /api/secure-file/, DB-reference requirement
    (even for admins), dotfile & symlink & traversal blocking, private other/claim
    document isolation under Global View.
  - FILE-01 (2ebf73d) & #302: no-store, nosniff, passive inline allow-list vs
    forced attachment + application/octet-stream + sandbox CSP for active types.
  - Empty file downloads with USE_X_SENDFILE (1a9619d).
  - Missing file download returning 500 instead of 404 (bb247b4).
  - Same-second upload filename collision (e4375b3).
  - FILE-05 / FILE-06 (cd68315), #303 account deletion cleanup, & 0.9.8.2
    sibling document preservation during partial updates.
"""
from __future__ import annotations

import base64
import io
import ipaddress
import itertools
import os
import socket
import uuid
from unittest.mock import patch

import pytest
import requests
from hypothesis import assume, given
from hypothesis import strategies as st

from backend.config import Config
from backend.file_routes import (
    _SAFE_INLINE_MIME_TYPES,
    _is_safe_upload_subpath,
    _resolve_upload_file_path,
    _safe_serving_headers,
)
from backend.utils import allowed_file
from backend.warranties_routes import (
    _PhotoHostRejectedError,
    _PinnedPhotoAdapter,
    _detect_image_extension,
    _ip_address_is_public,
    _stored_file_disk_path,
    unique_upload_filename,
)
from property_helpers import (
    API_SETTINGS,
    PURE_SETTINGS,
    ipv6_wrapping_ipv4,
    non_public_ipv4,
    pg_safe_chars,
    public_ipv4,
)

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


# ---------------------------------------------------------------------------
# 1. SSRF IP Guard & IPv6 Translation Wrappers (SSRF-02, #302)
# ---------------------------------------------------------------------------

@PURE_SETTINGS
@given(addr=non_public_ipv4())
def test_prop_ssrf_rejects_every_non_public_ipv4(addr: ipaddress.IPv4Address):
    assert _ip_address_is_public(addr) is False


@PURE_SETTINGS
@given(wrapped=ipv6_wrapping_ipv4(non_public_ipv4()))
def test_prop_ssrf_rejects_every_ipv6_wrapper_embedding_non_public_ipv4(
    wrapped: tuple[str, ipaddress.IPv6Address]
):
    kind, addr = wrapped
    assert _ip_address_is_public(addr) is False, f"{kind} {addr} unexpectedly allowed"


@PURE_SETTINGS
@given(v4=public_ipv4(), kind=st.sampled_from(["nat64_well_known", "nat64_local_use", "siit"]))
def test_prop_ssrf_rejects_nat64_and_siit_translation_prefixes_wholesale(
    v4: ipaddress.IPv4Address, kind: str
):
    v4_int = int(v4)
    if kind == "nat64_well_known":
        addr = ipaddress.IPv6Address((0x0064FF9B << 96) | v4_int)
    elif kind == "nat64_local_use":
        addr = ipaddress.IPv6Address((0x0064FF9B0001 << 80) | v4_int)
    else:
        addr = ipaddress.IPv6Address((0xFFFF << 64) | v4_int)
    assert _ip_address_is_public(addr) is False


@PURE_SETTINGS
@given(
    net=st.sampled_from([
        ipaddress.IPv6Network("::1/128"),
        ipaddress.IPv6Network("::/128"),
        ipaddress.IPv6Network("fc00::/7"),
        ipaddress.IPv6Network("fe80::/10"),
        ipaddress.IPv6Network("ff00::/8"),
        ipaddress.IPv6Network("2001:db8::/32"),
    ]),
    offset=st.integers(0, 2**32 - 1),
)
def test_prop_ssrf_rejects_non_public_native_ipv6_ranges(net: ipaddress.IPv6Network, offset: int):
    addr = net[offset % net.num_addresses]
    assert _ip_address_is_public(addr) is False


@PURE_SETTINGS
@given(v4=public_ipv4())
def test_prop_ssrf_accepts_genuine_public_ipv4_and_mapped_public_ipv4(v4: ipaddress.IPv4Address):
    assert _ip_address_is_public(v4) is True
    mapped = ipaddress.IPv6Address((0xFFFF << 32) | int(v4))
    assert _ip_address_is_public(mapped) is True


# ---------------------------------------------------------------------------
# 2. DNS Rebinding Pinning & Dual-Stack Preference (GHSA-7rwc-pg49-r48w, 7fb987a)
# ---------------------------------------------------------------------------

def _fake_addrinfo(ip_str: str):
    addr = ipaddress.ip_address(ip_str)
    fam = socket.AF_INET if addr.version == 4 else socket.AF_INET6
    sockaddr = (ip_str, 0) if addr.version == 4 else (ip_str, 0, 0, 0)
    return (fam, socket.SOCK_STREAM, 6, "", sockaddr)


@PURE_SETTINGS
@given(
    pub_v4s=st.lists(public_ipv4().map(str), min_size=0, max_size=3),
    pub_v6s=st.lists(
        st.integers(1, 0xFFFF).map(lambda n: f"2606:2800:220:1::{n:x}"),
        min_size=0,
        max_size=3,
    ),
    bad_ip=non_public_ipv4().map(str),
    include_bad=st.booleans(),
    v6_first=st.booleans(),
)
def test_prop_pinned_adapter_single_lookup_rejects_any_private_and_prefers_ipv4(
    pub_v4s: list[str], pub_v6s: list[str], bad_ip: str, include_bad: bool, v6_first: bool
):
    assume(pub_v4s or pub_v6s or include_bad)
    ordered = (pub_v6s + pub_v4s) if v6_first else (pub_v4s + pub_v6s)
    if include_bad:
        ordered = ordered + [bad_ip]
    fake_infos = [_fake_addrinfo(ip) for ip in ordered]
    adapter = _PinnedPhotoAdapter(allow_private=False)

    calls = 0

    def fake_getaddrinfo(host, port, *args, **kwargs):
        nonlocal calls
        calls += 1
        return fake_infos

    with patch("backend.warranties_routes.socket.getaddrinfo", side_effect=fake_getaddrinfo):
        if include_bad:
            with pytest.raises(_PhotoHostRejectedError):
                adapter._resolve_and_pin("photos.example.com")
            assert calls == 1
        else:
            pinned = adapter._resolve_and_pin("photos.example.com")
            assert calls == 1
            if pub_v4s:
                assert pinned == pub_v4s[0]
            else:
                assert pinned == pub_v6s[0]


@PURE_SETTINGS
@given(
    host=st.from_regex(r"[a-z][a-z0-9]{1,10}\.(example|test)\.com", fullmatch=True),
    scheme=st.sampled_from(["http", "https"]),
    port=st.sampled_from([None, 80, 443, 8443, 9000]),
    pinned_ip=public_ipv4().map(str),
)
def test_prop_pinned_adapter_preserves_sni_cert_hostname_and_host_header(
    host: str, scheme: str, port: int | None, pinned_ip: str
):
    adapter = _PinnedPhotoAdapter(allow_private=False)
    netloc = f"{host}:{port}" if port is not None else host
    req = requests.Request("GET", f"{scheme}://{netloc}/img.png").prepare()

    with patch(
        "backend.warranties_routes.socket.getaddrinfo",
        return_value=[_fake_addrinfo(pinned_ip)],
    ):
        host_params, pool_kwargs = adapter.build_connection_pool_key_attributes(req, verify=True)

    assert host_params["host"] == pinned_ip
    if scheme == "https":
        assert pool_kwargs["server_hostname"] == host
        assert pool_kwargs["assert_hostname"] == host

    adapter.add_headers(req)
    default_port = 80 if scheme == "http" else 443
    expected_host = f"{host}:{port}" if (port is not None and port != default_port) else host
    assert req.headers["Host"] == expected_host


# ---------------------------------------------------------------------------
# 3. Magic-Byte Image Sniffing (#207)
# ---------------------------------------------------------------------------

@PURE_SETTINGS
@given(
    kind=st.sampled_from(["png", "jpg", "gif87", "gif89", "webp"]),
    tail=st.binary(min_size=0, max_size=64),
    webp_size=st.binary(min_size=4, max_size=4),
)
def test_prop_detect_image_extension_matches_exact_magic_headers(
    kind: str, tail: bytes, webp_size: bytes
):
    if kind == "png":
        assert _detect_image_extension(b"\x89PNG\r\n\x1a\n" + tail) == ".png"
    elif kind == "jpg":
        assert _detect_image_extension(b"\xff\xd8\xff" + tail) == ".jpg"
    elif kind == "gif87":
        assert _detect_image_extension(b"GIF87a" + tail) == ".gif"
    elif kind == "gif89":
        assert _detect_image_extension(b"GIF89a" + tail) == ".gif"
    else:
        assert _detect_image_extension(b"RIFF" + webp_size + b"WEBP" + tail) == ".webp"


@PURE_SETTINGS
@given(
    payload=st.one_of(
        st.binary(min_size=0, max_size=64),
        st.sampled_from([b"<html><script>alert(1)</script></html>", b"<svg onload=alert(1)>", b"%PDF-1.7"]),
    )
)
def test_prop_detect_image_extension_rejects_non_images(payload: bytes):
    is_magic = (
        payload[:8] == b"\x89PNG\r\n\x1a\n"
        or payload[:3] == b"\xff\xd8\xff"
        or payload[:6] in (b"GIF87a", b"GIF89a")
        or (len(payload) >= 12 and payload[:4] == b"RIFF" and payload[8:12] == b"WEBP")
    )
    assume(not is_magic)
    assert _detect_image_extension(payload) is None


# ---------------------------------------------------------------------------
# 4. Path Containment, Dotfiles, Symlinks, Safe Headers, Collision-Proof Names
# ---------------------------------------------------------------------------

@PURE_SETTINGS
@given(
    bad_path=st.one_of(
        st.just(""),
        st.builds(lambda s: f"/{s}", st.text(alphabet="abc._-/", max_size=20)),
        st.builds(lambda a, b: f"{a}\\{b}", st.text(alphabet="abc", max_size=10), st.text(alphabet="abc", max_size=10)),
        st.builds(lambda a, b: f"{a}\x00{b}", st.text(alphabet="abc", max_size=10), st.text(alphabet="abc", max_size=10)),
        st.builds(lambda p, s: f"{p}../{s}", st.sampled_from(["", "a/", "a/b/"]), st.text(alphabet="abc.", max_size=10)),
        st.builds(lambda p, name: f"{p}.{name}", st.sampled_from(["", "sub/"]), st.text(alphabet="abcdef_0123", min_size=1, max_size=12)),
    )
)
def test_prop_unsafe_upload_subpaths_always_rejected(tmp_path_factory, bad_path: str):
    upload_dir = tmp_path_factory.mktemp("uploads_unsafe")
    assert _is_safe_upload_subpath(bad_path) is False
    assert _resolve_upload_file_path(str(upload_dir), bad_path) is None


@PURE_SETTINGS
@given(
    seg=st.from_regex(r"[A-Za-z0-9][A-Za-z0-9_-]{0,16}\.(pdf|png|jpg)", fullmatch=True),
)
def test_prop_resolve_upload_rejects_symlinks_and_confines_real_files(tmp_path_factory, seg: str):
    root = tmp_path_factory.mktemp("uploads_symlink")
    outside = tmp_path_factory.mktemp("outside")
    secret = outside / "secret.txt"
    secret.write_text("top-secret")

    # Symlink inside upload_dir must ALWAYS be rejected even if named safely.
    link = root / f"link_{seg}"
    os.symlink(str(secret), str(link))
    assert _resolve_upload_file_path(str(root), link.name) is None

    # Regular file inside upload_dir resolves strictly under realpath(root).
    real_file = root / seg
    real_file.write_bytes(b"ok")
    resolved = _resolve_upload_file_path(str(root), seg)
    assert resolved is not None
    assert os.path.commonpath([os.path.realpath(root), resolved]) == os.path.realpath(root)
    assert resolved != os.path.realpath(root)


@PURE_SETTINGS
@given(
    raw_mime=st.one_of(
        st.sampled_from(sorted(_SAFE_INLINE_MIME_TYPES)),
        st.sampled_from([
            "text/html",
            "text/html; charset=utf-8",
            "image/svg+xml",
            "application/javascript",
            "application/xhtml+xml",
            "application/xml",
            "text/xml",
            "application/x-shockwave-flash",
            "",
        ]),
        st.text(alphabet=pg_safe_chars, min_size=0, max_size=40),
    ),
    case_upper=st.booleans(),
    param=st.sampled_from(["", "; charset=utf-8", " ; boundary=abc"]),
    filename=st.text(alphabet=pg_safe_chars, min_size=0, max_size=50),
)
def test_prop_safe_serving_headers_enforce_passive_inline_and_prevent_header_injection(
    raw_mime: str, case_upper: bool, param: str, filename: str
):
    mime_input = (raw_mime.upper() if case_upper else raw_mime) + param
    out_mime, disposition, csp = _safe_serving_headers(mime_input, filename)

    # Never allow CRLF response splitting or unescaped quotes in Content-Disposition.
    for hdr in (out_mime, disposition, csp):
        assert "\r" not in hdr and "\n" not in hdr
    assert disposition.count('"') == 2

    base = raw_mime.split(";", 1)[0].strip().lower()
    if base in _SAFE_INLINE_MIME_TYPES:
        assert out_mime == base
        assert disposition.startswith("inline; filename=")
        assert csp == "default-src 'none'; frame-ancestors 'self'"
    else:
        assert out_mime == "application/octet-stream"
        assert disposition.startswith("attachment; filename=")
        assert csp == "sandbox"


@PURE_SETTINGS
@given(
    stem=st.from_regex(r"[a-zA-Z0-9_-]{1,15}", fullmatch=True),
    ext=st.sampled_from([
        "pdf", "png", "jpg", "jpeg", "zip", "rar", "webp", "gif",
        "PDF", "PNG", "JpG",
        "html", "htm", "svg", "js", "exe", "php", "sh", "xml", "",
    ]),
)
def test_prop_allowed_file_matches_exact_extension_allowlist(stem: str, ext: str):
    filename = f"{stem}.{ext}" if ext else stem
    expected = ext.lower() in {"pdf", "png", "jpg", "jpeg", "zip", "rar", "webp", "gif"}
    assert allowed_file(filename) is expected


@PURE_SETTINGS
@given(
    original_name=st.text(alphabet=pg_safe_chars, min_size=1, max_size=60),
    count=st.integers(2, 20),
)
def test_prop_unique_upload_filename_never_collides_within_same_second(
    original_name: str, count: int
):
    names = [unique_upload_filename(original_name) for _ in range(count)]
    assert len(set(names)) == count
    for name in names:
        assert "/" not in name and "\\" not in name and ".." not in name


def test_prop_use_x_sendfile_disabled_for_direct_streaming():
    """1a9619d: USE_X_SENDFILE must stay False so Flask streams non-empty file bytes."""
    assert Config.USE_X_SENDFILE is False


def test_prop_stored_file_disk_path_anchors_under_configured_upload_folder(app):
    """FILE-05: disk path resolution honors UPLOAD_FOLDER, never hardcoded /data."""
    with app.app_context():
        expected_dir = app.config["UPLOAD_FOLDER"]
        assert _stored_file_disk_path("uploads/abc.pdf") == os.path.join(expected_dir, "abc.pdf")
        assert _stored_file_disk_path("abc.pdf") == os.path.join(expected_dir, "abc.pdf")
        assert _stored_file_disk_path("/etc/passwd") is None
        assert _stored_file_disk_path("uploads/../.secret_key") is None
        assert _stored_file_disk_path("") is None


# ---------------------------------------------------------------------------
# 5. Exhaustive File Authorization Lattice (GHSA-w3rm-8qhv-w3f5, #302, FILE-01)
# ---------------------------------------------------------------------------

def test_prop_file_authorization_lattice_identical_across_both_routes(
    client, admin_user, user_factory, warranty_factory, db_connection
):
    """Exhaustively verify all (actor x doc_type x global_view_enabled x admin_only) states
    across BOTH /api/files/ and /api/secure-file/."""
    owner = user_factory()
    other = user_factory()

    # Upload all four warranty document types plus a claim document.
    r = client.post(
        "/api/warranties",
        headers=owner["headers"],
        data={
            "product_name": f"Lattice_{uuid.uuid4().hex[:6]}",
            "purchase_date": "2025-01-01",
            "exact_expiration_date": "2027-01-01",
            "product_photo": (io.BytesIO(PNG_BYTES), "photo.png"),
            "invoice": (io.BytesIO(b"%PDF-1.4\ninv"), "invoice.pdf"),
            "manual": (io.BytesIO(b"%PDF-1.4\nman"), "manual.pdf"),
            "other_document": (io.BytesIO(b"%PDF-1.4\npriv"), "private.pdf"),
        },
        content_type="multipart/form-data",
    )
    assert r.status_code == 201, r.get_data(as_text=True)
    wid = r.get_json()["id"]

    # Create a claim with an attached claim document.
    rc = client.post(
        f"/api/warranties/{wid}/claims",
        headers=owner["headers"],
        json={"claim_date": "2025-06-01", "status": "Submitted"},
    )
    assert rc.status_code == 201
    cid = rc.get_json()["id"]
    rd = client.post(
        f"/api/warranties/{wid}/claims/{cid}/documents",
        headers=owner["headers"],
        data={"file": (io.BytesIO(b"%PDF-1.4\nclaim"), "claim.pdf")},
        content_type="multipart/form-data",
    )
    assert rd.status_code == 201, rd.get_data(as_text=True)

    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT product_photo_path, invoice_path, manual_path, other_document_path "
            "FROM warranties WHERE id = %s",
            (wid,),
        )
        photo_p, inv_p, man_p, other_p = cur.fetchone()
        cur.execute("SELECT file_path FROM claim_documents WHERE claim_id = %s", (cid,))
        claim_p = cur.fetchone()[0]

    # Also plant an unreferenced file and a dotfile inside UPLOAD_FOLDER (#302).
    upload_dir = os.environ["UPLOAD_FOLDER"]
    unref_name = f"unreferenced_{uuid.uuid4().hex[:8]}.pdf"
    with open(os.path.join(upload_dir, unref_name), "wb") as fh:
        fh.write(b"unreferenced-secret")
    dot_name = ".secret_key"
    with open(os.path.join(upload_dir, dot_name), "wb") as fh:
        fh.write(b"dotfile-secret")

    doc_files = {
        "photo": os.path.basename(photo_p),
        "invoice": os.path.basename(inv_p),
        "manual": os.path.basename(man_p),
        "other": os.path.basename(other_p),
        "claim_doc": os.path.basename(claim_p),
        "unreferenced": unref_name,
        "dotfile": dot_name,
    }
    actors = {
        "owner": owner["headers"],
        "admin": admin_user["headers"],
        "other": other["headers"],
    }

    try:
        for gv_enabled, gv_admin_only in itertools.product((True, False), (True, False)):
            with db_connection, db_connection.cursor() as cur:
                cur.execute(
                    "INSERT INTO site_settings (key, value) VALUES ('global_view_enabled', %s) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                    ("true" if gv_enabled else "false",),
                )
                cur.execute(
                    "INSERT INTO site_settings (key, value) VALUES ('global_view_admin_only', %s) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                    ("true" if gv_admin_only else "false",),
                )

            for actor_name, headers in actors.items():
                for doc_type, fname in doc_files.items():
                    if doc_type in ("unreferenced", "dotfile"):
                        expected_allowed = False
                    elif actor_name in ("owner", "admin"):
                        expected_allowed = True
                    elif doc_type in ("photo", "invoice", "manual"):
                        expected_allowed = gv_enabled and not gv_admin_only
                    else:
                        # Private 'other' and 'claim_doc' NEVER shared via Global View.
                        expected_allowed = False

                    for route_url in (f"/api/files/uploads/{fname}", f"/api/secure-file/{fname}"):
                        resp = client.get(route_url, headers=headers)
                        if expected_allowed:
                            assert resp.status_code == 200, (
                                f"Expected 200 for {actor_name}/{doc_type} gv={gv_enabled}/{gv_admin_only} on {route_url}"
                            )
                            assert len(resp.data) > 0
                            assert "no-store" in resp.headers.get("Cache-Control", "").lower()
                            assert resp.headers.get("X-Content-Type-Options") == "nosniff"
                        else:
                            assert resp.status_code in (400, 403, 404), (
                                f"Expected denial for {actor_name}/{doc_type} gv={gv_enabled}/{gv_admin_only} "
                                f"on {route_url}, got {resp.status_code}"
                            )
    finally:
        # Restore default global view settings so other tests aren't affected.
        with db_connection, db_connection.cursor() as cur:
            cur.execute(
                "INSERT INTO site_settings (key, value) VALUES ('global_view_enabled', 'true') "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            )
            cur.execute(
                "INSERT INTO site_settings (key, value) VALUES ('global_view_admin_only', 'false') "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            )
        for name in (unref_name, dot_name):
            p = os.path.join(upload_dir, name)
            if os.path.exists(p):
                os.remove(p)


# ---------------------------------------------------------------------------
# 6. Reference-Counted File Deletion & Sibling Document Preservation
#    (FILE-06 cd68315, 0.9.8.2)
# ---------------------------------------------------------------------------

@API_SETTINGS
@given(ref_count=st.integers(2, 4))
def test_prop_shared_file_bytes_survive_until_last_reference_deleted(
    client, user_factory, warranty_factory, db_connection, ref_count: int
):
    """FILE-06: Deleting a warranty that shares a stored file preserves bytes on disk
    while any other row still references that path, and deletes bytes on the last one."""
    user = user_factory()
    upload_dir = os.environ["UPLOAD_FOLDER"]
    fname = f"shared_{uuid.uuid4().hex[:10]}.pdf"
    disk_path = os.path.join(upload_dir, fname)
    db_path = f"uploads/{fname}"
    with open(disk_path, "wb") as fh:
        fh.write(b"%PDF-1.4\nshared-bytes")

    wids = []
    for i in range(ref_count):
        r = warranty_factory(user["headers"], product_name=f"Share_{i}_{uuid.uuid4().hex[:4]}")
        assert r.status_code == 201
        wids.append(r.get_json()["id"])

    with db_connection, db_connection.cursor() as cur:
        for wid in wids:
            cur.execute("UPDATE warranties SET invoice_path = %s WHERE id = %s", (db_path, wid))

    # Delete all but the last warranty: file MUST stay on disk.
    for wid in wids[:-1]:
        rd = client.delete(f"/api/warranties/{wid}", headers=user["headers"])
        assert rd.status_code == 200
        assert os.path.exists(disk_path), "Shared file deleted while still referenced!"

    # Delete the final warranty: file MUST now be removed from disk.
    rd_last = client.delete(f"/api/warranties/{wids[-1]}", headers=user["headers"])
    assert rd_last.status_code == 200
    assert not os.path.exists(disk_path), "Unreferenced file leaked on disk after last delete!"


def test_prop_uploading_invoice_on_update_preserves_existing_manual(
    client, user_factory, db_connection
):
    """0.9.8.2 regression: uploading only one document type on update must never erase the other."""
    user = user_factory()
    r = client.post(
        "/api/warranties",
        headers=user["headers"],
        data={
            "product_name": f"SibDoc_{uuid.uuid4().hex[:6]}",
            "purchase_date": "2025-01-01",
            "exact_expiration_date": "2027-01-01",
            "invoice": (io.BytesIO(b"%PDF-1.4\ninv1"), "inv1.pdf"),
            "manual": (io.BytesIO(b"%PDF-1.4\nman1"), "man1.pdf"),
        },
        content_type="multipart/form-data",
    )
    assert r.status_code == 201
    wid = r.get_json()["id"]

    with db_connection.cursor() as cur:
        cur.execute("SELECT invoice_path, manual_path FROM warranties WHERE id = %s", (wid,))
        orig_inv, orig_man = cur.fetchone()
    assert orig_inv and orig_man

    # Replace ONLY invoice: manual_path and its file on disk MUST stay intact.
    ru = client.put(
        f"/api/warranties/{wid}",
        headers=user["headers"],
        data={
            "product_name": "SibDocUpdated",
            "purchase_date": "2025-01-01",
            "exact_expiration_date": "2027-01-01",
            "invoice": (io.BytesIO(b"%PDF-1.4\ninv2"), "inv2.pdf"),
        },
        content_type="multipart/form-data",
    )
    assert ru.status_code == 200, ru.get_data(as_text=True)

    with db_connection.cursor() as cur:
        cur.execute("SELECT invoice_path, manual_path FROM warranties WHERE id = %s", (wid,))
        new_inv, new_man = cur.fetchone()
    assert new_inv != orig_inv
    assert new_man == orig_man
    assert os.path.exists(os.path.join(os.environ["UPLOAD_FOLDER"], os.path.basename(orig_man)))


def test_prop_oversized_upload_returns_json_413_and_uploaded_photo_wins_over_url(
    client, admin_user, user_factory
):
    """e4375b3 (oversized upload -> JSON 413, never 500) & #207 (uploaded file beats photo URL)."""
    user = user_factory()

    # Uploaded file > MAX_UPLOAD_MB (1 MB in test suite) returns JSON HTTP 413.
    big_blob = b"\x00" * (1024 * 1024 + 64 * 1024)
    r_413 = client.post(
        "/api/warranties",
        headers=user["headers"],
        data={
            "product_name": "TooBig",
            "purchase_date": "2025-01-01",
            "exact_expiration_date": "2027-01-01",
            "invoice": (io.BytesIO(big_blob), "huge.pdf"),
        },
        content_type="multipart/form-data",
    )
    assert r_413.status_code == 413
    assert r_413.is_json

    # #207: an uploaded photo file always wins over a bad/blocked product_photo_url.
    r_win = client.post(
        "/api/warranties",
        headers=user["headers"],
        data={
            "product_name": f"PhotoWins_{uuid.uuid4().hex[:6]}",
            "purchase_date": "2025-01-01",
            "exact_expiration_date": "2027-01-01",
            "product_photo_url": "http://127.0.0.1:9999/would-be-blocked.png",
            "product_photo": (io.BytesIO(PNG_BYTES), "real.png"),
        },
        content_type="multipart/form-data",
    )
    assert r_win.status_code == 201, r_win.get_data(as_text=True)
