"""Which site adapter reads a URL (host table, then host suffixes, then the path rules of hosted platforms), and
the helpers the adapters share."""

import httpx
import pytest

from yggdrasil.tools.web.adapters import adapter_for, discourse, scholar, stackexchange, statuspage, v2ex
from yggdrasil.tools.web.adapters.common import cn_datetime, fragment_text


@pytest.mark.parametrize(
    ("url", "adapter"),
    [
        ("https://space.stackexchange.com/questions/37775", stackexchange.question),
        ("https://Space.Meta.StackExchange.com/q/1439", stackexchange.question),
        ("https://dl.acm.org/doi/10.1145/3859372", scholar.paper),
        ("https://agupubs.onlinelibrary.wiley.com/doi/10.1029/2019GL086890", scholar.paper),
        ("https://doi.org/10.1145/3859372", scholar.doi_link),
        ("https://forums.swift.org/t/embedded-swift/90355", discourse.topic),
        ("https://status.example.com/incidents/abcdefgh1234", statuspage.incident),
        # A site's own adapter wins over the path rules: V2EX topics have Discourse's path shape.
        ("https://www.v2ex.com/t/694359", v2ex.topic),
        # Only the publishers known to be walled: Zenodo has the same /doi/ paths and reads by itself.
        ("https://zenodo.org/doi/10.5281/zenodo.3509134", None),
        ("https://notstackexchange.com/questions/1", None),
        ("https://example.com/blog/post", None),
    ],
)
def test_adapter_for_picks_by_host_then_suffix_then_path(url: str, adapter: object) -> None:
    assert adapter_for(httpx.URL(url)) is adapter


def test_fragment_text_falls_back_to_plain_text_when_markdown_conversion_fails() -> None:
    assert (
        fragment_text("<p>See <a href='https://e.com'>this</a> &amp; that.</p>") == "See [this](https://e.com) & that."
    )
    # markdownify calls int() on the start attribute.
    assert fragment_text('<p>Steps:</p><ol start="½"><li>one</li><li>two &amp; three</li></ol>') == (
        "Steps:\none\ntwo & three"
    )


def test_fragment_text_does_not_convert_huge_fragments() -> None:
    # Conversion is quadratic in the length of a list; a hostile page must not hold the process for minutes.
    text = fragment_text("<ol>" + "<li>item</li>" * 10_000 + "</ol>")
    assert text.splitlines() == ["item"] * 10_000  # plain lines, not a numbered Markdown list


def test_cn_datetime_reads_zoneless_stamps_as_utc_and_survives_junk() -> None:
    assert cn_datetime("2026-01-01T00:00:00") == cn_datetime("2026-01-01T00:00:00Z") == "2026-01-01 08:00（北京时间）"
    assert cn_datetime("9999-12-31T23:59:59Z") == cn_datetime(True) == cn_datetime(None) == "未知时间"
