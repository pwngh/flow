"""Records one synthetic session slowly, for the crash tests to kill.

    python crash_child.py <home> <calls>

Prints "ready" once the recorder exists, waits for a line on standard input,
then feeds it ``calls`` request and answer pairs, a short pause after each,
then the seal, and then waits to be killed.
"""

import sys
import time

from sessions import Sim, body, sse, text, tool_result, tool_use, user

home, calls = sys.argv[1], int(sys.argv[2])
sim = Sim(__import__("pathlib").Path(home))
print("ready", flush=True)
sys.stdin.readline()  # the start gate
q = "Synthetic question?"
messages = [user(q)]
for i in range(calls):
    call = tool_use(f"toolu_{i}", "lookup_employee", {"id": f"E-{i}"})
    last = i == calls - 1
    answer = sse([text("Done.")]) if last else sse([text("Checking."), call], "tool_use")
    sim.call(body(list(messages)), answer)
    time.sleep(0.002)
    if not last:
        messages += [{"role": "assistant", "content": [text("Checking."), call]},
                     {"role": "user", "content": [tool_result(f"toolu_{i}", f"record {i}")]}]
sim.seal()
print("sealed", flush=True)
time.sleep(3600)  # every child dies by SIGKILL
