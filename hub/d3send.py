"""Send a D3-mini job with videos/images of any size (files travel via the AIFILES object store).
python -m hub.d3send --questions-json '{"q":{"type":"choice","criteria":{"a":"...","b":"..."}}}' [--state TXT]
                     [--video f.mp4]... [--image f.png]... [--queue]"""
import argparse, asyncio, json
from . import cli, core, files


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--questions-json", required=True, help="D3 'questions' object: {id: {type, criteria, ...}}")
    ap.add_argument("--state")
    ap.add_argument("--video", action="append", default=[])
    ap.add_argument("--image", action="append", default=[])
    ap.add_argument("--queue", action="store_true")
    a = ap.parse_args()
    payload = {"questions": json.loads(a.questions_json)}
    if a.state:
        payload["state"] = a.state
    nc = await core.connect()
    keys = []
    try:
        for kind, paths in (("videos_obj", a.video), ("images_obj", a.image)):
            for p in paths:
                keys.append(await files.put(nc, p))
                payload.setdefault(kind, []).append(keys[-1])
        out = await cli.run(nc, "d3", "systemone", payload, a.queue)
        print(json.dumps(out, indent=2, ensure_ascii=False))
    finally:
        for k in keys:  # adapter deletes on use; this covers failures before it ran
            await files.delete(nc, k)
        await core.close(nc)


if __name__ == "__main__":
    asyncio.run(main())
