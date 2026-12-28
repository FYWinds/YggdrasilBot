"""X (Twitter) posts, read through :mod:`yggdrasil.tools.x`."""

import httpx

from yggdrasil.core.log import LOGGER
from yggdrasil.runtime import snapshot
from yggdrasil.tools import x
from yggdrasil.tools.errors import ToolError
from yggdrasil.tools.post import Block, Count, Icon, Post
from yggdrasil.tools.web.model import AdapterResult, Extracted


async def post(client: httpx.AsyncClient, url: httpx.URL) -> AdapterResult:
    pid = x.post_id(str(url))
    if pid is None:
        return None
    try:
        post = await x.read_post(pid, x.provider(snapshot().search_providers), client=client)
    except x.PostGone:
        raise
    except ToolError as exc:
        LOGGER.warning("x post {} unreadable: {}", pid, exc)
        return None  # FxTwitter down and no X API: the generic path may still get the text
    return Extracted(
        final_url=post.url,
        title=f"{x.who(post)} 在 X 上的帖子",
        text=x.format_post(post),
        via=post.via,
        images=[m.url for m in post.images()],
    )


def card_key(url: httpx.URL) -> str | None:
    pid = x.post_id(str(url))
    return f"x:{pid}" if pid is not None else None


async def card(client: httpx.AsyncClient, url: httpx.URL) -> Post | None:
    pid = x.post_id(str(url))
    if pid is None:
        return None
    return card_post(await x.read_post(pid, x.provider(snapshot().search_providers), client=client))


def card_post(post: x.Post) -> Post:
    # Ids grow with time, and a conversation holds the posts this one answers and the author's own that follow it.
    above = [p for p in post.thread if int(p.id) < int(post.id)]
    blocks = [
        Block("text", post.text),
        Block("title", post.article_title),
        Block("article", post.article_text),
        *(Block("option", label, votes) for label, votes in post.poll),
        Block("note", post.community_note),
    ]
    counts: tuple[tuple[Icon, str, int | None], ...] = (
        ("replies", "回复", post.replies),
        ("reposts", "转发", post.reposts),
        ("quotes", "引用", post.quotes),
        ("likes", "赞", post.likes),
        ("views", "浏览", post.views),
    )
    return Post(
        site="x",
        url=post.url,
        author=post.author,
        handle=post.handle,
        avatar=post.avatar,
        when=x.when(post),
        blocks=blocks,
        media=post.media,
        counts=[Count(icon, label, x.count(n)) for icon, label, n in counts if n is not None],
        quote=card_post(post.quote) if post.quote is not None else None,
        quote_gone=post.quote_gone,
        above=[card_post(p) for p in above],
        more_below=len(post.thread) - len(above),
    )
