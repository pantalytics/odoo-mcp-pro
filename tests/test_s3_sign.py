"""``S3Settings``: the bucket's five settings, checked, and the Bucket they describe.

The SigV4 signing (AWS's published test vectors included) is
odoo-open-file-upload's and tested there.
"""

import pytest

from mcp_server_odoo.s3_sign import S3Settings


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


def test_settings_open_a_virtual_hosted_bucket():
    s = S3Settings("https://fsn1.your-objectstorage.com", "fsn1", "b", "a", "topsecret")
    bucket = s.open_bucket()
    assert bucket.url("x/a b.pdf") == "https://b.fsn1.your-objectstorage.com/x/a%20b.pdf"
    assert bucket.region == "fsn1" and "topsecret" not in repr(bucket)
    url = bucket.presign_put("x/a.pdf", 60, content_length=3)
    assert url.startswith(s.origin + "/x/a.pdf?") and "content-length" in url
