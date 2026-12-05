"""The repo lane is served through local_complete and the serving probe checks its diff by applying it (#2328)."""
import pytest

from harness import completion, delegate, local_tools, serving_probe as sp
from tests.test_mcp_delegate import fake  # noqa: F401

FIX = ("--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n def add(a, b):\n-    return a - b\n+    return a + b\n")
WRONG = FIX.replace("a + b", "a * b")
NOWHERE = FIX.replace("return a - b", "return a * b")


def test_the_repo_lane_is_answered_by_its_adopted_route_with_its_own_system_prompt(fake):  # noqa: F811
    got = local_tools.complete("fix add", "repo")
    assert fake.routed == ["repo"] and got["lane"] == "repo"
    assert fake.seen[0]["messages"][0]["content"] == completion.SYSTEM["repo"]


def test_an_unknown_lane_is_still_refused(fake):  # noqa: F811
    with pytest.raises(delegate.Refused, match="not a text lane"):
        delegate.complete("repos", "x")
    assert fake.routed == []


@pytest.mark.parametrize("text", [FIX, "```diff\n" + FIX + "```", "Here is the fix:\n\n" + FIX])
def test_a_diff_that_applies_and_fixes_the_test_passes(text):
    sp.check_repo(text)


@pytest.mark.parametrize("text,word", [(WRONG, "still fails"), (NOWHERE, "does not apply"), ("return a + b", "no unified diff")])
def test_a_diff_that_does_not_fix_the_test_fails_with_its_reason(text, word):
    with pytest.raises(sp.Failed, match=word):
        sp.check_repo(text)
