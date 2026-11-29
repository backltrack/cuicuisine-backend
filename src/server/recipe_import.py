"""Recipe import from recipe websites (Marmiton, 750g, Cuisine AZ, Journal des Femmes...).

These sites expose the recipe as schema.org/Recipe JSON-LD. The page is fetched here
(the Flutter web client cannot do it because of CORS), the Recipe object is extracted
and returned in a normalized shape. Ingredient lines are kept as raw text: the client
parses them and maps them to the book ingredients.
"""

import html
import ipaddress
import json
import re
import socket
import urllib.request
from urllib.parse import urlparse

from server.debugLog import log

MAX_PAGE_SIZE = 5 * 1024 * 1024  # 5 MB
TIMEOUT_SECONDS = 10
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)

_LD_JSON_RE = re.compile(
    r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.S | re.I,
)
_TAG_RE = re.compile(r"<[^>]+>")


class RecipeImportError(Exception):
    """code: 'invalid_url' | 'fetch_failed' | 'no_recipe'"""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


def _check_url(url: str) -> None:
    """Only public http(s) URLs: the server must not be usable to probe its own network."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise RecipeImportError("invalid_url")
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or 443)
    except socket.gaierror:
        raise RecipeImportError("fetch_failed", "unknown host")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise RecipeImportError("invalid_url", "non public address")


class _CheckedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Validates every redirect target before following it."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_CheckedRedirectHandler)


def _fetch(url: str) -> str:
    _check_url(url)
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
    )
    try:
        with _opener.open(request, timeout=TIMEOUT_SECONDS) as response:
            raw = response.read(MAX_PAGE_SIZE + 1)
            charset = response.headers.get_content_charset() or "utf-8"
    except RecipeImportError:
        raise
    except Exception as e:
        log.warning(f"recipe import fetch failed for {url}: {e}")
        raise RecipeImportError("fetch_failed", str(e))
    if len(raw) > MAX_PAGE_SIZE:
        raise RecipeImportError("fetch_failed", "page too large")
    return raw.decode(charset, errors="replace")


def _is_recipe(node) -> bool:
    if not isinstance(node, dict):
        return False
    t = node.get("@type")
    return t == "Recipe" or (isinstance(t, list) and "Recipe" in t)


def _find_recipe(node):
    """Depth-first search of a Recipe object (handles lists, @graph and nesting)."""
    if _is_recipe(node):
        return node
    if isinstance(node, list):
        children = node
    elif isinstance(node, dict):
        children = node.values()
    else:
        return None
    for child in children:
        found = _find_recipe(child)
        if found is not None:
            return found
    return None


def _clean(text) -> str:
    if not isinstance(text, str):
        return ""
    text = html.unescape(_TAG_RE.sub(" ", text))
    lines = [re.sub(r"[ \t\xa0]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def _instructions(node) -> list:
    """Flattens recipeInstructions (string, HowToStep, HowToSection, lists) into step texts."""
    if node is None:
        return []
    if isinstance(node, str):
        text = _clean(node)
        return [text] if text else []
    if isinstance(node, list):
        steps = []
        for child in node:
            steps.extend(_instructions(child))
        return steps
    if isinstance(node, dict):
        if "itemListElement" in node:  # HowToSection
            return _instructions(node["itemListElement"])
        text = _clean(node.get("text") or node.get("name"))
        return [text] if text else []
    return []


def _yield(value) -> str:
    if isinstance(value, list):
        value = next((v for v in value if v), "")
    return _clean(str(value)) if value not in (None, "") else ""


def extract_recipe(page: str) -> dict:
    for block in _LD_JSON_RE.findall(page):
        try:
            data = json.loads(block.strip())
        except ValueError:
            continue
        recipe = _find_recipe(data)
        if recipe is None:
            continue
        ingredients = recipe.get("recipeIngredient") or recipe.get("ingredients") or []
        if isinstance(ingredients, str):
            ingredients = [ingredients]
        return {
            "name": _clean(recipe.get("name")),
            "recipeYield": _yield(recipe.get("recipeYield")),
            "prepTime": recipe.get("prepTime") or "",
            "cookTime": recipe.get("cookTime") or "",
            "totalTime": recipe.get("totalTime") or "",
            "ingredients": [c for c in (_clean(i) for i in ingredients) if c],
            "steps": _instructions(recipe.get("recipeInstructions")),
        }
    raise RecipeImportError("no_recipe")


def import_recipe_from_url(url: str) -> dict:
    result = extract_recipe(_fetch(url))
    result["sourceUrl"] = url
    return result
