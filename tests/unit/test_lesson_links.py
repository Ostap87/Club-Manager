"""What a lesson link may be: YouTube or Google Drive over https, in canonical form."""

from __future__ import annotations

import pytest

from app.modules.lessons.links import LinkRefused, parse_link

VIDEO = "dQw4w9WgXcQ"  # any 11 characters of the right alphabet
FILE = "1AbCdEfGhIjKlMnOpQrStUvWxYz012345"


W = f"https://www.youtube.com/watch?v={VIDEO}"  # the canonical YouTube form
F = f"https://drive.google.com/file/d/{FILE}/view"  # the canonical Drive form
YV, DF = ("youtube", f"video:{VIDEO}"), ("drive", f"file:{FILE}")


@pytest.mark.parametrize(
    ("raw", "url", "kind"),
    [
        (W, W, YV),
        (f"https://youtube.com/watch?v={VIDEO}&si=abc&utm_source=x&feature=share", W, YV),
        (f"https://m.youtube.com/watch?v={VIDEO}", W, YV),
        (f"https://youtu.be/{VIDEO}?si=tracking", W, YV),
        (f"https://youtu.be/{VIDEO}?t=90", f"{W}&t=90s", YV),
        (f"{W}&t=1m30s", f"{W}&t=90s", YV),
        (f"https://www.youtube.com/shorts/{VIDEO}", W, YV),
        (f"  HTTPS://WWW.YOUTUBE.COM/watch?v={VIDEO}  ", W, YV),
        (
            "https://www.youtube.com/playlist?list=PLabcdefghij0123",
            "https://www.youtube.com/playlist?list=PLabcdefghij0123",
            ("youtube", "playlist:PLabcdefghij0123"),
        ),
        (f"{F}?usp=sharing", F, DF),
        # Google's resource key is a part of the address: without it other people get
        # "request access". What only tracks is dropped; a key that is not one too.
        (f"{F}?usp=drive_link&resourcekey=0-AbCdEf_123", f"{F}?resourcekey=0-AbCdEf_123", DF),
        (f"{F}?resourcekey=0-abc%22onmouseover%3Dx&usp=sharing", F, DF),
        (f"{F}?resourcekey={'k' * 65}", F, DF),
        (
            f"https://drive.google.com/open?id={FILE}&resourcekey=0-key",
            f"{F}?resourcekey=0-key",
            DF,
        ),
        (f"https://drive.google.com/open?id={FILE}", F, DF),
        (f"https://drive.google.com/u/0/file/d/{FILE}/view", F, DF),
        (f"https://drive.google.com/file/u/2/d/{FILE}/view", F, DF),
        (f"https://docs.google.com/file/d/{FILE}/edit", F, DF),
        (
            f"https://drive.google.com/drive/folders/{FILE}?usp=sharing",
            f"https://drive.google.com/drive/folders/{FILE}",
            ("drive", f"folder:{FILE}"),
        ),
        (
            f"https://drive.google.com/drive/u/1/folders/{FILE}?resourcekey=0-key&usp=sharing",
            f"https://drive.google.com/drive/folders/{FILE}?resourcekey=0-key",
            ("drive", f"folder:{FILE}"),
        ),
        (
            f"https://docs.google.com/presentation/d/{FILE}/edit#slide=1",
            f"https://docs.google.com/presentation/d/{FILE}",
            ("drive", f"presentation:{FILE}"),
        ),
        (
            f"https://docs.google.com/document/u/1/d/{FILE}/edit?resourcekey=0-key",
            f"https://docs.google.com/document/d/{FILE}?resourcekey=0-key",
            ("drive", f"document:{FILE}"),
        ),
        # A playlist by its embed address is the playlist, not a video called "videoseries".
        (
            "https://www.youtube.com/embed/videoseries?list=PLabcdefghij0123&si=x",
            "https://www.youtube.com/playlist?list=PLabcdefghij0123",
            ("youtube", "playlist:PLabcdefghij0123"),
        ),
        (f"https://www.youtube.com/embed/{VIDEO}", W, YV),
        # A video opened inside a playlist is the lesson of that one video.
        (f"{W}&list=PLabcdefghij0123&index=3", W, YV),
        (f"https://youtu.be/{VIDEO}?list=PLabcdefghij0123&t=30", f"{W}&t=30s", YV),
    ],
)
def test_accepted_links_are_kept_canonical(raw: str, url: str, kind: tuple[str, str]) -> None:
    link = parse_link(raw)
    assert (link.url, (link.provider, link.ref)) == (url, kind)


@pytest.mark.parametrize(
    ("raw", "key"),
    [
        ("", "lessons.error.url_empty"),
        ("   ", "lessons.error.url_empty"),
        (f"http://www.youtube.com/watch?v={VIDEO}", "lessons.error.url_https"),
        (f"javascript:alert(1)//youtube.com/watch?v={VIDEO}", "lessons.error.url_https"),
        (f"data:text/html,youtube.com/watch?v={VIDEO}", "lessons.error.url_https"),
        (f"//www.youtube.com/watch?v={VIDEO}", "lessons.error.url_https"),
        (f"www.youtube.com/watch?v={VIDEO}", "lessons.error.url_https"),
        (f"https://youtube.com.evil.example/watch?v={VIDEO}", "lessons.error.url_host"),
        (f"https://evilyoutube.com/watch?v={VIDEO}", "lessons.error.url_host"),
        (f"https://youtube.com@evil.example/watch?v={VIDEO}", "lessons.error.url_host"),
        (f"https://user:pass@www.youtube.com/watch?v={VIDEO}", "lessons.error.url_host"),
        (f"https://www.youtube.com:8443/watch?v={VIDEO}", "lessons.error.url_host"),
        (f"https://vimeo.com/{VIDEO}", "lessons.error.url_host"),
        (f"https://drive.google.com.example.org/file/d/{FILE}/view", "lessons.error.url_host"),
        (f"https://google.com/file/d/{FILE}/view", "lessons.error.url_host"),
        (f"https://evil.example\\@www.youtube.com/watch?v={VIDEO}", "lessons.error.url_form"),
        (f"https://www.youtube.com/watch?v={VIDEO} extra", "lessons.error.url_form"),
        ("https://www.youtube.com/watch?v=short", "lessons.error.url_form"),
        ("https://www.youtube.com/@club", "lessons.error.url_form"),
        ("https://www.youtube.com/", "lessons.error.url_form"),
        ("https://www.youtube.com/embed/videoseries", "lessons.error.url_form"),
        ("https://www.youtube.com/embed/videoseries?list=x", "lessons.error.url_form"),
        ("https://drive.google.com/drive/u/x/folders/" + FILE, "lessons.error.url_form"),
        ("https://drive.google.com/drive/my-drive", "lessons.error.url_form"),
        ("https://docs.google.com/forms/d/abcdefghijklmnop/viewform", "lessons.error.url_form"),
        ("https://www.youtube.com/watch?v=" + "a" * 2000, "lessons.error.url_long"),
    ],
)
def test_other_links_are_refused(raw: str, key: str) -> None:
    with pytest.raises(LinkRefused) as exc:
        parse_link(raw)
    assert exc.value.key == key
