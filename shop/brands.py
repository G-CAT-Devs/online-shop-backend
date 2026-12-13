"""Brand detection for the catalogue.

The supplier catalogues name products by their brand ("Gemini Pro 3 Months",
"CapCut Pro 1 Month", "Microsoft Office 365 Plus") but carry no brand field, and a
storefront needs brands to be browsable: customers shop "ChatGPT", not
"provider 75".

Detection is a keyword table, deliberately explicit and ordered longest-first so
"Muse AI" wins over "AI". It is only ever a **suggestion**: an operator can
override `Product.brand` in the admin, and a product whose brand cannot be
determined keeps an empty value rather than a wrong one.
"""

from __future__ import annotations

import re

# keyword (lowercase) -> display name. Order does not matter: matching is by
# longest keyword, so a more specific entry always wins.
BRANDS: dict[str, str] = {
    # AI assistants
    "chatgpt": "ChatGPT",
    "chat gpt": "ChatGPT",
    "openai": "ChatGPT",
    "gpt": "ChatGPT",
    "claude": "Claude",
    "anthropic": "Claude",
    "gemini": "Gemini",
    "copilot": "Copilot",
    "perplexity": "Perplexity",
    "grok": "Grok",
    "cursor": "Cursor",
    "windsurf": "Windsurf",
    "lovable": "Lovable",
    "bolt": "Bolt.new",
    "replit": "Replit",
    "v0": "v0",
    "devin": "Devin",
    "manus": "Manus",
    "suno": "Suno",
    "midjourney": "Midjourney",
    "runway": "Runway",
    "higgsfield": "Higgsfield",
    "elevenlabs": "ElevenLabs",
    "eleven labs": "ElevenLabs",
    "muse ai": "Muse AI",
    "muse": "Muse AI",
    "gumloop": "Gumloop",
    "n8n": "n8n",
    "lovable pro": "Lovable",
    "gamma": "Gamma",
    "granola": "Granola",
    "notion": "Notion",
    "quillbot": "QuillBot",
    "grammarly": "Grammarly",
    "jasper": "Jasper",
    "descript": "Descript",
    "canva": "Canva",
    "openart": "OpenArt",
    "langsmith": "LangSmith",
    "langchain": "LangSmith",
    "openrouter": "OpenRouter",
    "magic patterns": "Magic Patterns",
    "pangram": "Pangram",
    "ploy": "Ploy",
    "supercut": "Supercut",
    "textexpander": "TextExpander",
    "readwise": "Readwise",
    "waking up": "Waking Up",
    "brain.fm": "Brain.fm",
    "brainfm": "Brain.fm",
    "customer.io": "Customer.io",
    "customerio": "Customer.io",
    "intercom": "Intercom",
    "fin": "Intercom",
    "stripe atlas": "Stripe Atlas",
    "stripe": "Stripe",
    "mercury": "Mercury",
    "railway": "Railway",
    "veo": "Veo",
    "google flow": "Veo",
    "flow": "Veo",
    # dev tools
    "github": "GitHub",
    "gitlab": "GitLab",
    "vercel": "Vercel",
    "netlify": "Netlify",
    "factory": "Factory",
    "sentry": "Sentry",
    "posthog": "PostHog",
    "linear": "Linear",
    "framer": "Framer",
    "warp": "Warp",
    "resend": "Resend",
    "mobbin": "Mobbin",
    "jam": "Jam",
    "wispr": "Wispr",
    "mobbin ": "Mobbin",
    "codex": "Codex",
    # media / streaming
    "capcut": "CapCut",
    "adobe": "Adobe",
    "photoshop": "Adobe",
    "autodesk": "Autodesk",
    "figma": "Figma",
    "sketch": "Sketch",
    "amazon prime": "Amazon Prime",
    "prime video": "Amazon Prime",
    "netflix": "Netflix",
    "spotify": "Spotify",
    "apple music": "Apple Music",
    "apple tv": "Apple TV",
    "youtube": "YouTube",
    "crunchyroll": "Crunchyroll",
    "disney": "Disney+",
    "hulu": "Hulu",
    "udemy": "Udemy",
    "coursera": "Coursera",
    "duolingo": "Duolingo",
    "kindle": "Kindle",
    # productivity / office
    "microsoft": "Microsoft",
    "office 365": "Microsoft",
    "excel": "Microsoft",
    "ilovepdf": "iLovePDF",
    "linkedin": "LinkedIn",
    "google one": "Google One",
    "google": "Google",
    "zoom": "Zoom",
    "slack": "Slack",
    "trello": "Trello",
    "todoist": "Todoist",
    "evernote": "Evernote",
    "surfshark": "Surfshark",
    "nordvpn": "NordVPN",
    "nord vpn": "NordVPN",
    "proton": "Proton",
    "outlook": "Outlook",
    "expressvpn": "ExpressVPN",
    "icloud": "iCloud",
    "microsoft 365": "Microsoft",
}

# Longest keyword first, so "amazon prime" beats "amazon".
_ORDERED = sorted(BRANDS.items(), key=lambda kv: len(kv[0]), reverse=True)

_WORD_SPLIT = re.compile(r"[^a-z0-9]+")


def detect_brand(name: str | None) -> str:
    """Return the brand a product name points at, or ``""`` when unsure.

    Matching is on word boundaries so "adapt" does not match "ad" and "v0" does
    not match inside another word.
    """
    if not name:
        return ""
    haystack = " " + " ".join(_WORD_SPLIT.split(name.lower())).strip() + " "
    for keyword, display in _ORDERED:
        needle = " " + " ".join(_WORD_SPLIT.split(keyword)).strip() + " "
        if needle.strip() and needle in haystack:
            return display
    return ""


def brands_in(names) -> dict[str, int]:
    """Count detected brands across names. Used by the operator command."""
    counts: dict[str, int] = {}
    for name in names:
        brand = detect_brand(name) or "(unknown)"
        counts[brand] = counts.get(brand, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))


__all__ = ["BRANDS", "brands_in", "detect_brand"]
