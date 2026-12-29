"""Only installed as diagnostics.py inside a disposable, synthetic Chrome fixture."""

import traceback
from . import chrome


def command(args, edition):
    try:
        return exercise(args)
    except Exception:
        traceback.print_exc()
        return 1


def exercise(args):
    if len(args) != 1 or not (chrome.BRAIN.parent / ".synthetic-wire").exists():
        return 2

    class TestLink(chrome.Link):
        @property
        def registered(self):
            return True

    link = TestLink()
    mode = args[0]
    if mode == "version":
        link.probe()
        return 0 if link.update == "current" else 9
    if mode == "disconnect":
        link.probe(True)
        return 0

    def act(step):
        checks = 0

        def valid():
            nonlocal checks
            checks += 1
            return mode not in ("cancel", "changed") or checks == 1

        return link.act(
            "https://example.test/work", "Sample - Work - Google Chrome", chrome.payload(step), valid
        )

    if mode == "images":
        result=act({"op":"page_images","text":"ridge"})
        assert result["status"]=="ok" and len(result["images"])==1
        row=result["images"][0]
        assert row["label"]=="Snowy ridge" and "url" not in row
        one=act(dict(op="image_bytes",text=row["ref"],value=0))
        assert one["total"]==44004 and one["chunk"]=="A"*44000
        two=act(dict(op="image_bytes",text=row["ref"],value=44000))
        assert two["offset"]==44000 and two["chunk"]=="AAAA"
        return 0

    if mode == "bound":
        rows = act({"op": "inspect", "text": "Topic"})["rows"]
        assert len(rows) == 1 and rows[0]["label"] == "Topic"
        token = rows[0]["_local"]
        assert len(token) == 32
        evidence = act(dict(op="field_state", field="Topic", text="Marine life"))
        assert (
            evidence["fieldState"] == "matches"
            and not evidence["rows"]
            and "Marine life" not in str(evidence)
        )
        step = {"op": "fill", "fields": [dict(label="Topic", text="Water", binding=token)]}
        assert act(step)["status"] == "ok"
        assert act(step)["status"] == "miss"
        return 0
    if mode in ("fill", "changed"):
        result = act(
            dict(
                op="fill",
                emptyOnly=True,
                fields=[
                    dict(label="Topic", text="Marine life"),
                    dict(label="Document", text="1. Heron\n2. Seal\n3. Dolphin"),
                ],
            )
        )
        assert result["status"] == ("ok" if mode == "fill" else "blocked")
        return 0
    result = act(
        dict(op="edit", field="Document", unit="items", first=1, stride=2, style="bold", state="on")
        if mode == "pattern"
        else dict(op="edit", field="Document", distinct_fonts="items", count=3)
    )
    if mode == "cancel":
        assert result["status"] == "blocked"
    elif mode == "lost":
        assert result["status"] == "uncertain"
    else:
        assert result["status"] == "ok" and result["via"] == "companion"
        assert result["code"] == 3 and result["rows"] == []
    return 0
