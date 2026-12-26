"""Fakes are put together from pieces, so that this file passes the check itself."""
import pytest

from check_secrets import scan

N = "123456789" + "012"
HEX = "0123456789abcdef0"


@pytest.mark.parametrize("line", [
    "key = AKIA" + "ABCDEFGHIJKLMNOP",
    "aws_secret_access_key" + " = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    '"aws_session_token"' + ': "' + "A" * 40 + '"',
    f"arn:aws:iam::{N}:role/x", f"arn:aws:ec2:us-west-2:{N}:instance/x",
    f"account={N}", f'"accountId": "{N}"', f"AWS_ACCOUNT_ID: {N}", f"{N}.dkr.ecr.us-west-2.amazonaws.com",
    "i-" + HEX, "vol-" + HEX,
    "tskey-" + "auth-abcdef123", "https://reader.tail1234" + ".ts.net/",
    "ghp_" + "a" * 36, "-----BEGIN RSA" + " PRIVATE KEY-----", "BUDGET_EMAIL=someone" + "@gmail.com",
])
def test_caught_without_showing_the_secret(line):
    [problem] = scan("notes.md", f"first\n{line}\n")
    assert problem.startswith("notes.md:2: ") and line not in problem


@pytest.mark.parametrize("path", ["infra/.env", ".env.local", "infra/cdk.context.json", "infra/cdk.out/T.json",
                                  "data/reader.db", "x/key.pem", ".aws/credentials"])
def test_files_that_never_belong_in_git(path):
    assert scan(path, "")


def test_ordinary_content_passes():
    text = "ami-01b116f65cddaed67\nhttps://reader.<tailnet>.ts.net\n1787654321012 words\nsomeone@example.com\nBUDGET_EMAIL=\n"
    assert scan("infra/.env.example", text) == []
