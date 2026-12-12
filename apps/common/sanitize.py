"""HTML sanitising for user-authored rich text (lesson content, descriptions) and plain-text stripping for everything else.
Output is safe to render as HTML by a frontend: no scripts, no event handlers, no javascript: URLs, links forced to rel=noopener."""
import nh3

RICH_TAGS = {"p", "br", "strong", "b", "em", "i", "u", "s", "ul", "ol", "li", "h2", "h3", "h4", "blockquote", "code", "pre", "a", "img", "hr",
             "table", "thead", "tbody", "tr", "th", "td", "span", "sub", "sup"}
RICH_ATTRS = {"a": {"href", "title"}, "img": {"src", "alt", "title", "width", "height"}, "th": {"colspan", "rowspan"}, "td": {"colspan", "rowspan"},
              "code": {"class"}, "span": {"class"}}
URL_SCHEMES = {"http", "https", "mailto"}


def clean_html(value: str) -> str:
    return nh3.clean(value or "", tags=RICH_TAGS, attributes=RICH_ATTRS, url_schemes=URL_SCHEMES, link_rel="noopener noreferrer nofollow")


def clean_text(value: str) -> str:
    """Strips every tag; entities are decoded back so plain text round-trips (a frontend must still escape on render)."""
    import html

    return html.unescape(nh3.clean(value or "", tags=set(), attributes={})).strip()
