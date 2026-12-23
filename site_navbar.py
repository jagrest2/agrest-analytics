"""Install the shared Agrest Analytics navigation on FastAPI HTML pages."""

import re

from fastapi import FastAPI, Request, Response


NAV_ID = b'id="agrest-site-nav"'
BODY_TAG = re.compile(rb"<body\b[^>]*>", re.IGNORECASE)
PAGES = (
    ("/core.html", "Rankings"),
    ("/team_stats.html", "Team Stats"),
    ("/player_stats.html", "Player Stats"),
    ("/projection.html", "Projections"),
)
STYLE = """
<style>
    #agrest-site-nav .agrest-brand {
  color: #fff;
  font-weight: 700;
  margin-inline-end: .4rem;
  text-decoration: none;
}
#agrest-site-nav .agrest-brand:is(:hover, :focus-visible) {
  text-decoration: underline;
}
  #agrest-site-nav {
    box-sizing: border-box;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: .45rem;
    padding: .65rem max(1rem, calc((100% - 1400px) / 2));
    background: #15314b;
    font: 600 .875rem system-ui, sans-serif;
  }
  #agrest-site-nav .agrest-brand { color: #fff; font-weight: 700; margin-inline-end: .4rem; }
  #agrest-site-nav form { margin: 0; padding: 0; border: 0; background: transparent; }
  #agrest-site-nav button {
    display: block;
    padding: .45rem .7rem;
    border: 1px solid #aebfce;
    border-radius: .35rem;
    background: #f3f6fa;
    color: #15314b;
    font: inherit;
    cursor: pointer;
  }
  #agrest-site-nav button:hover { background: #dce8f3; }
  #agrest-site-nav button[aria-current="page"] { background: #cbdff1; border-color: #cbdff1; }
  #agrest-site-nav button:focus-visible { outline: 2px solid #fff; outline-offset: 2px; }
  nav:not(#agrest-site-nav) a:is([href="team_stats.html"], [href="/team_stats.html"],
    [href="player_stats.html"], [href="/player_stats.html"],
    [href="projection.html"], [href="/projection.html"]) { display: none; }
  nav:not(#agrest-site-nav):has(> a):not(:has(> :not(a))):not(:has(> a:not(
    [href="team_stats.html"], [href="/team_stats.html"],
    [href="player_stats.html"], [href="/player_stats.html"],
    [href="projection.html"], [href="/projection.html"]
  ))) { display: none; }
</style>
"""


def navbar_markup(request: Request):
    season = request.query_params.get("season", "")
    season_field = (
        f'<input type="hidden" name="season" value="{season}">'
        if re.fullmatch(r"[0-9]{4}", season) else ""
    )
    buttons = []
    for path, label in PAGES:
        current = ' aria-current="page"' if request.url.path == path else ""
        buttons.append(
            f'<form action="{path}" method="get">{season_field}'
            f'<button type="submit"{current}>{label}</button></form>'
        )
    return (STYLE + '<nav id="agrest-site-nav" aria-label="Site navigation">'
            + '<a class="agrest-brand" href="/core.html">Agrest Analytics</a>'
            + "".join(buttons) + "</nav>").encode("utf-8")


def install_site_navbar(app: FastAPI):
    @app.middleware("http")
    async def add_site_navbar(request, call_next):
        response = await call_next(request)
        content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if (
            request.method == "HEAD" or response.status_code != 200 or content_type != "text/html"
            or response.headers.get("content-encoding", "identity").lower() != "identity"
            or "attachment" in response.headers.get("content-disposition", "").lower()
        ):
            return response

        body = b"".join([chunk async for chunk in response.body_iterator])
        if NAV_ID not in body:
            markup = navbar_markup(request)
            body, inserted = BODY_TAG.subn(lambda match: match[0] + markup, body, count=1)
            if not inserted:
                body = markup + body

        # Preserve cookies and other original headers. File validators describe the
        # original body, so remove them when serving the page with the navbar.
        rendered = Response(body, status_code=response.status_code, background=response.background)
        rendered.raw_headers = [
            (name, value) for name, value in response.raw_headers
            if name not in {b"content-length", b"etag", b"last-modified", b"accept-ranges"}
        ] + [(b"content-length", str(len(body)).encode("ascii"))]
        return rendered
