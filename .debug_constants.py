import inspect

import plugins.memory.holographic.consolidation as c

print("file:", c.__file__)
print("CORRECTION_OVERLAP:", c._CORRECTION_OVERLAP)
print("FORGET_OVERLAP:", c._FORGET_OVERLAP)
print("DUPLICATE_OVERLAP:", c._DUPLICATE_OVERLAP)
src = inspect.getsource(c.plan_candidate)
print("correction branch present:", 'candidate.operation == "correction"' in src)
print("number of 'action=' assignments:", src.count("action="))
