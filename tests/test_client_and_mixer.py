"""Reading and editing against a stand-in for LYNX that keeps four snapshots, as LYNX does."""
import base64
import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from lynx_mcp import mix_tools
from lynx_mcp.client import Client, LynxError, explain_refusal


class FakeLynx(Client):
    def __init__(self, document):
        super().__init__()
        self.document, self.revision, self.snapshots, self.guard = document, 1, [], threading.Lock()

    def call(self, op, args=None, *, write=False, timeout=75):
        args = args or {}
        time.sleep(0.001)
        with self.guard:
            if op == "project.edit":
                if "flAutomationPpq" in self.document:
                    raise LynxError("Project field is not on the editable document allowlist", "invalid")
                if args["expectedRevision"] != self.revision:
                    raise LynxError("Project changed", "changed")
                for step in args["patch"]:
                    self.document[step["path"][1:]] = step["value"]
                self.revision, self.snapshots = self.revision + 1, []
                return {"changed": True}
            assert op == "project.read"
            if "snapshotId" not in args:
                self.snapshots = [*self.snapshots[-3:], (object(), json.dumps(self.document).encode())]
                key, data = self.snapshots[-1]
            else:
                key, data = next((s for s in self.snapshots if s[0] is args["snapshotId"]), (None, b""))
                if key is None:
                    raise LynxError("Project snapshot expired, changed or has the wrong hash; start a new read", "changed")
            start = args.get("offset", 0)
            page = data[start:start + 200]
            return {"snapshotId": key, "documentHash": hashlib.sha256(data).hexdigest(), "totalBytes": len(data), "projectId": "p",
                    "controlEpoch": "e", "revision": self.revision, "data": base64.b64encode(page).decode(),
                    **({"nextOffset": start + 200} if start + 200 < len(data) else {})}


def test_side_by_side_reads_and_edits_all_succeed():
    lynx = FakeLynx({"count": 0, "text": "x" * 3000})

    def add(document):
        document["count"] += 1
    with ThreadPoolExecutor(12) as pool:
        reads = [pool.submit(lynx.read_document) for _ in range(12)]
        edits = [pool.submit(lynx.edit_document, add) for _ in range(6)]
        for job in reads + edits:
            job.result()
    assert lynx.document["count"] == 6


def test_a_refusal_names_the_field_that_causes_it():
    with pytest.raises(LynxError, match="FL Studio.*editable=true") as caught:
        FakeLynx({"bpm": 120, "flAutomationPpq": 96}).edit_document(lambda d: d.update(bpm=130))
    assert caught.value.code == "blocked"


@pytest.mark.parametrize("path, named", [("/mixer/0/effects/1/mix", True), ("/mixer/0/effects", True), ("/mixer/0/effects/0/mix", False),
                                         ("/mixer/0/effects/10/mix", False), ("/mixer/0/name", False)])
def test_a_titled_effect_is_named_only_when_the_edit_changes_it(path, named):
    document = {"mixer": [{"name": "Bass", "effects": [{}, {"title": "My EQ"}]}]}
    refusal = LynxError("Project field is not on the editable document allowlist", "invalid")
    told = explain_refusal(refusal, document, [{"op": "replace", "path": path, "value": 1}])
    assert ("'My EQ' (track 'Bass', slot 1)" in str(told)) == named and (told is refusal) != named


def test_mixer_tracks_in_use():
    def track(name, **more):
        return {"name": name, "volume": 0.8, "pan": 0.0, "muted": False, "solo": False, **more}
    # As in FL Studio templates, every empty track is sent to a bus.
    mixer = [track("Master"), track("Insert 1", sends=[[4, 1.0]]), track("Kick", sends=[[5, 1.0]]), track("Insert 3", sends=[[4, 1.0]]),
             track("Bus"), track("Insert 5", sends=[[6, 1.0]]), track("Insert 6"), track("Insert 7", effects=[{}]), track("Insert 8")]
    assert mix_tools._in_use({"mixer": mixer, "channels": [{"mixer": 1}, {"mixer": -1}]}) == [0, 1, 2, 4, 5, 6, 7]
