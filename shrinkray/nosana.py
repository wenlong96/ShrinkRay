"""Worker inference. Only the coordinator holds Nosana credentials."""

from __future__ import annotations

import json
import re
import sys
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from .cloud import credential, setting
from .model import ChatModel

BASE = "https://inference.nosana.com/v1"


def _chat_capable(name, info):
    # /models also lists embeddings. Older entries may omit the token limit.
    limit = info.get("max_output_tokens")
    if limit in (0, 1, "0", "1"):
        return False
    return not re.search(r"(?:^|[\W_])(?:embed(?:ding)?s?|rerank(?:er)?)(?:$|[\W_])", name, re.I)


def catalog(key):
    request = urllib.request.Request(BASE + "/models")
    request.add_unredirected_header("Authorization", "Bearer " + key)
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            data = json.load(response)["data"]
        models = {
            item["id"]: item
            for item in data
            if isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and item["id"].strip()
            and item.get("available", True)
        }
    except urllib.error.HTTPError as exc:
        raise ValueError(
            f"Nosana model list returned HTTP {exc.code}. Check NOSANA_API_KEY and inference access."
        ) from exc
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Invalid response from Nosana model list") from exc
    if not models:
        raise ValueError(
            "No models are currently served by Nosana. Retry later or use a dedicated deployment."
        )
    return models


def show(models):
    for name, item in models.items():
        note = "" if _chat_capable(name, item) else "   (unsuitable for chat)"
        print(
            f"  {name}   context {item.get('context_length','?')}   output {item.get('max_output_tokens','?')}{note}"
        )


def configured(names=None, endpoint=None):
    names = names or [
        v.strip() for v in setting("SHRINKRAY_NOSANA_MODEL").split(",") if v.strip()
    ]
    if endpoint:
        url = urlsplit(endpoint)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username is not None
            or url.query
            or url.fragment
            or not url.path.endswith("/chat/completions")
        ):
            raise ValueError(
                "Use the full HTTPS /v1/chat/completions URL for your own Nosana deployment"
            )
        if not names:
            raise ValueError(
                "Give the deployment's served model ID using --nosana-model"
            )
        # Do not forward the Nosana account key to a custom server.
        key = credential("NOSANA_DEPLOYMENT_KEY")
    else:
        key = credential("NOSANA_API_KEY")
        endpoint = BASE + "/chat/completions"
        available = catalog(key)
        models = {n: item for n, item in available.items() if _chat_capable(n, item)}
        if any(n in available and n not in models for n in names):
            raise ValueError("Selected Nosana model cannot generate chat responses. Choose a chat model.")
        if not models:
            raise ValueError("No Nosana chat models are currently available. Try again later.")
        if not names and (sys.stdin is None or not sys.stdin.isatty()):
            names = [next(iter(models))]
        if not names or any(n not in models for n in names):
            print("Currently available from Nosana")
            show(models)
            if names:
                raise ValueError(
                    "Unavailable Nosana model(s) "
                    + ", ".join(n for n in names if n not in models)
                )
            names = [
                input(
                    "Nosana worker model ID (choose an open-weight coding model) > "
                ).strip()
            ]
            if names[0] not in models:
                raise ValueError("Choose a listed model ID")
    if any(not n.strip() for n in names):
        raise ValueError("Empty worker model ID")
    return [ChatModel(url=endpoint, model=n, key=key) for n in dict.fromkeys(names)]
