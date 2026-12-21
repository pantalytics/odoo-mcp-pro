"""SigV4 by hand, checked against what AWS publishes.

The generic vectors are AWS's Signature Version 4 test suite (Apache-2.0,
as shipped in botocore's tests/unit/auth/aws4_testsuite): credentials
AKIDEXAMPLE, region us-east-1, service "service", 2015-08-30T12:36:00Z. The
S3 ones are the worked examples in AWS's S3 documentation ("Signature
Calculations for the Authorization Header" and "Authenticating Requests:
Using Query Parameters"), examplebucket, 2013-05-24.
"""

import calendar
import hashlib
from urllib.parse import parse_qs, urlsplit

import pytest

from mcp_server_odoo import s3_sign
from mcp_server_odoo.s3_sign import S3Settings, presign, sign_headers

SUITE_KEY = ("AKIDEXAMPLE", "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY")
DATE = [("X-Amz-Date", "20150830T123600Z")]
HOST = [("Host", "example.amazonaws.com")]
UNRESERVED = "-._~0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"

# (case, method, path, query, extra headers, body, signature)
SUITE = [
    ("get-vanilla", "GET", "/", [], [], "", "5fa00fa31553b73ebf1942676e86291e8372ff2a2260956d9b8aae1d763fbf31"),
    ("get-vanilla-query-order-key-case", "GET", "/", [("Param2", "value2"), ("Param1", "value1")], [], "", "b97d918cfa904a5beff61c982a1b6f458b799221646efd99d3219ec94cdf2500"),
    ("get-vanilla-query-order-encoded", "GET", "/", [("Param-3", "Value3"), ("Param", "Value2"), ("\u1234", "Value1")], [], "", "371d3713e185cc334048618a97f809c9ffe339c62934c032af5a0e595648fcac"),
    ("get-vanilla-query-unreserved", "GET", "/", [(UNRESERVED, UNRESERVED)], [], "", "9c3e54bfcdf0b19771a7f523ee5669cdf59bc7cc0884027167c21bb143a40197"),
    ("get-vanilla-utf8-query", "GET", "/", [("\u1234", "bar")], [], "", "2cdec8eed098649ff3a119c94853b13c643bcf08f8b0a1d91e12c9027818dd04"),
    ("get-unreserved", "GET", "/" + UNRESERVED, [], [], "", "07ef7494c76fa4850883e2b006601f940f8a34d404d0cfa977f52a65bbf5f24f"),
    ("get-utf8", "GET", "/\u1234", [], [], "", "8318018e0b0f223aa2bbf98705b62bb787dc9c0e678f255a891fd03141be5d85"),
    ("get-header-value-trim", "GET", "/", [], [("My-Header1", " value1"), ("My-Header2", ' "a   b   c"')], "", "acc3ed3afb60bb290fc8d2dd0098b9911fcaa05412b367055dee359757a9c736"),
    ("get-header-key-duplicate", "GET", "/", [], [("My-Header1", "value2"), ("My-Header1", "value2"), ("My-Header1", "value1")], "", "c9d5ea9f3f72853aea855b47ea873832890dbdd183b4468f858259531a5138ea"),
    ("get-header-value-order", "GET", "/", [], [("My-Header1", "value4"), ("My-Header1", "value1"), ("My-Header1", "value3"), ("My-Header1", "value2")], "", "08c7e5a9acfcfeb3ab6b2185e75ce8b1deb5e634ec47601a50643f830c755c01"),
    ("post-vanilla-query", "POST", "/", [("Param1", "value1")], [], "", "28038455d6de14eafc1f9222cf5aa6f1a96197d7deb8263271d420d138af7f11"),
    ("post-header-key-sort", "POST", "/", [], [("My-Header1", "value1")], "", "c5410059b04c1ee005303aed430f6e6645f61f4dc9e1461ec8f8916fdf18852c"),
    ("post-x-www-form-urlencoded", "POST", "/", [], [("Content-Type", "application/x-www-form-urlencoded")], "Param1=value1", "ff11897932ad3f4e8b18135d722051e5ac45fc38421b1da7b9d196a0fe09473a"),
]  # fmt: skip


@pytest.mark.parametrize("case", SUITE, ids=[c[0] for c in SUITE])
def test_aws_sigv4_test_suite(case):
    _, method, path, query, extra, body, expected = case
    headers = HOST + extra + DATE
    auth = s3_sign.authorization(
        *SUITE_KEY,
        "us-east-1",
        "service",
        method,
        path,
        query,
        headers,
        hashlib.sha256(body.encode()).hexdigest(),
    )
    assert auth.endswith(f"Signature={expected}")
    assert auth.startswith(
        "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20150830/us-east-1/service/aws4_request, "
    )


def test_suite_canonical_request_get_vanilla():
    creq = s3_sign.canonical_request("GET", "/", [], HOST + DATE, s3_sign.EMPTY_SHA256)
    assert creq == (
        "GET\n/\n\nhost:example.amazonaws.com\nx-amz-date:20150830T123600Z\n\n"
        "host;x-amz-date\n" + s3_sign.EMPTY_SHA256
    )


DOC = S3Settings(
    endpoint="https://s3.amazonaws.com",
    region="us-east-1",
    bucket="examplebucket",
    access_key="AKIAIOSFODNN7EXAMPLE",
    secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
)
DOC_NOW = calendar.timegm((2013, 5, 24, 0, 0, 0))


def test_s3_doc_presigned_get():
    url = presign(DOC, "GET", "test.txt", expires=86400, now=DOC_NOW)
    params = parse_qs(urlsplit(url).query)
    assert url.startswith("https://examplebucket.s3.amazonaws.com/test.txt?")
    assert params["X-Amz-Signature"] == [
        "aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404"
    ]
    assert params["X-Amz-SignedHeaders"] == ["host"]


def test_s3_doc_ranged_get_header_signing():
    headers = sign_headers(DOC, "GET", "test.txt", headers={"Range": "bytes=0-9"}, now=DOC_NOW)
    assert headers["authorization"] == (
        "AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/aws4_request, "
        "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date, "
        "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"
    )
    assert headers["x-amz-content-sha256"] == s3_sign.EMPTY_SHA256


def test_presign_signs_content_length_and_keeps_the_key_readable():
    url = presign(
        DOC,
        "PUT",
        "uploads/a b/ü.pdf",
        query=(("partNumber", "2"), ("uploadId", "x/y")),
        headers={"Content-Length": "5"},
        now=DOC_NOW,
    )
    parts = urlsplit(url)
    assert parts.path == "/uploads/a%20b/%C3%BC.pdf"
    params = parse_qs(parts.query)
    assert params["X-Amz-SignedHeaders"] == ["content-length;host"]
    assert params["uploadId"] == ["x/y"] and "uploadId=x%2Fy" in parts.query


def test_presign_refuses_an_expiry_sigv4_cannot_carry():
    with pytest.raises(ValueError):
        presign(DOC, "GET", "k", expires=8 * 24 * 3600)


def test_body_is_signed_for_server_side_calls():
    a = sign_headers(DOC, "POST", "k", body=b"<x/>", now=DOC_NOW)
    b = sign_headers(DOC, "POST", "k", body=b"<y/>", now=DOC_NOW)
    assert a["x-amz-content-sha256"] == hashlib.sha256(b"<x/>").hexdigest()
    assert a["authorization"] != b["authorization"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"endpoint": "ftp://x"},
        {"endpoint": "https://x.com/path"},
        {"bucket": "with.dot"},
        {"region": ""},
        {"secret_key": ""},
    ],
)
def test_settings_refuse_what_cannot_work(kwargs):
    base = dict(
        endpoint="https://fsn1.your-objectstorage.com",
        region="fsn1",
        bucket="b",
        access_key="a",
        secret_key="s",
    )
    with pytest.raises(ValueError):
        S3Settings(**{**base, **kwargs})


def test_settings_host_is_virtual_hosted_and_hides_the_secret():
    s = S3Settings("https://fsn1.your-objectstorage.com", "fsn1", "b", "a", "topsecret")
    assert s.host == "b.fsn1.your-objectstorage.com"
    assert s.origin == "https://b.fsn1.your-objectstorage.com"
    assert "topsecret" not in repr(s)
