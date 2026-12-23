"""Authenticated document presentation only; both editions use the same live API."""
from pathlib import Path
from html import escape
import re

CLASSIC_ASSETS = {
    "console.css": "text/css", "operator.css": "text/css",
    "phone.css": "text/css", "operator-settings.css": "text/css",
    "console.js": "application/javascript", "operator.js": "application/javascript",
    "operator-settings.js": "application/javascript", "phone.js": "application/javascript",
    "phone-model.js": "application/javascript", "button-cap.svg": "image/svg+xml",
    "mishka-brand-banner.png": "image/png",
    "vendor/three.core.min.js": "application/javascript",
    "vendor/three.module.min.js": "application/javascript",
    "vendor/LICENSE.three": "text/plain",
}
CLASSIC_VIEW_ASSETS = frozenset({
    "/console/classic/" + name for name in (
        "console.css", "operator.css", "operator.js", "mishka-brand-banner.png", "button-cap.svg")
})


# V12 CAD/brand exports are optional private deployment artifacts, not
# assumptions about a public checkout. All routes have fixed filenames.
V12_PRIVATE_ASSETS = frozenset({
    "clinic.js", "clinic.css", "cad-v9.css", "cad-phone.js",
    "device-studio-up.webp", "device-studio-down.webp", "mishka-brand.svg",
    "phone-model.js", "paper.js", "vendor/ibmplexsans-latin.woff2",
    "vendor/ibmplexsans-cyrillic.woff2",
})


def v12_available(root: Path) -> bool:
    try:
        return all((root / name).is_file() and (root / name).stat().st_size
                   for name in V12_PRIVATE_ASSETS)
    except OSError:
        return False


def edition_document(root: Path, *, operator: bool, viewer: bool, edition: str,
                     private_assets_allowed: bool = True) -> str:
    available = private_assets_allowed and v12_available(root)
    fallback = edition != "classic" and not available
    classic = edition == "classic" or fallback
    source = (root / "classic" if classic else root) / ("operator.html" if operator else "index.html")
    document = source.read_text(encoding="utf-8")
    if classic:
        for name in CLASSIC_ASSETS:
            document = document.replace('"/console/' + name, '"/console/classic/' + name)
        # Preserve the old pixels; make each original logo separately actionable
        # without an image rescale or an internal navigation disguised as branding.
        document = re.sub(r'<a class="brand-link"[^>]*>\s*(<img class="brand-banner"[^>]*>)\s*</a>',
            r'<span class="brand-link classic-brand-links">\1'
            '<a href="https://nzdorovie.ru/" aria-label="Наше Здоровье" target="_blank" rel="noopener noreferrer"></a>'
            '<a href="https://archidigital.pro/" aria-label="ARCHIDIGITAL" target="_blank" rel="noopener noreferrer"></a></span>',
            document, count=1)
    if viewer:
        document = document.replace('<body class="operator-console">',
            '<body class="operator-console" data-operator-view="status">')
        document = document.replace('action="/stand/logout"', 'action="/stand/operator-logout"').replace(
            '<a class="nav-tab" href="/console">Телефон</a>', '<span class="nav-tab">Только просмотр</span>')
    # Preserve the edition on both same-role documents even without JS.
    if classic:
        document = document.replace('href="/console/operator"', 'href="/console/operator?edition=classic"')
        document = document.replace('href="/console"', 'href="/console?edition=classic"')
    target = "/console/operator" if operator else "/console"
    destination = target + ("?edition=new" if classic else "?edition=classic")
    # The new desk already has its edition picker inside Preferences.
    # Preserve a single keyboard-accessible return on the untouched classic desk,
    # and keep the explicit status when the private display kit is absent.
    if not available:
        switch = '<span role="status" id="console-edition-fallback">Исходный интерфейс · новый недоступен</span>'
    elif classic:
        switch = f'<a class="tool-button" id="console-edition-switch" href="{escape(destination)}">Новый интерфейс</a>'
    else:
        switch = ""

    document = document.replace('<form class="logout-form"', switch + '<form class="logout-form"', 1)
    supports_locale = classic and (root / "legacy-i18n.js").is_file()
    script = ('<link rel="stylesheet" href="/console/edition.css">'
              f'<script src="/console/edition.js" data-switch="{str(available).lower()}"'
              f' data-classic="{str(classic).lower()}" data-locale="{str(supports_locale).lower()}"></script>')
    if supports_locale:
        script += '<script defer src="/console/legacy-i18n.js"></script>'
    return document.replace('</head>', script + '</head>', 1)
