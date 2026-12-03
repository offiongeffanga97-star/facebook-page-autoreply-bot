#!/usr/bin/env python
"""Chat with the brain locally, no Meta needed.   python simulate.py [--mock] [--guidelines path] [--psid id]
Commands: /reset (new thread)  /state (mood, format progress)  /quit"""
import argparse
import asyncio
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mock", action="store_true", help="use the offline mock LLM")
    ap.add_argument("--guidelines", default=None)
    ap.add_argument("--psid", default="sim-user")
    a = ap.parse_args()
    if a.mock:
        os.environ["LLM_MOCK"] = "1"
    from app.brain import Brain
    from app.config import load_settings
    from app.memory import Memory
    s = load_settings()
    if a.guidelines:
        s.guidelines_path = type(s.guidelines_path)(a.guidelines)
    mem = Memory(":memory:")
    brain = Brain(s, mem)
    print(f"LLM: {'MOCK' if s.use_mock_llm else s.llm_model}. Type as a customer. /state /reset /quit")
    psid = a.psid
    while True:
        try:
            text = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if text in ("/quit", "/q"):
            break
        if text == "/reset":
            psid += "+"
            print("(new thread)")
            continue
        if text == "/state":
            print(mem.get_state(psid), "| format done:", mem.format_done(psid))
            continue
        if not text:
            continue
        res = await brain.respond(psid, text, time.time() * 1000)
        c = res.classification
        if c:
            print(f"  [emotion={c['emotion']}({c['intensity']:g}) intent={c['intent']} lang={c.get('language')} "
                  f"conf={c['confidence']:.2f}] -> {res.action}: {res.reason}")
        for r in res.replies:
            print(f"bot> {r}")
        if res.action == "escalate":
            print(f"  [OWNER ALERT] {res.notify_text}")


asyncio.run(main())
