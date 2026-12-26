"""Per-motor alert state, independent of polling, transport and movement."""
from .protocol import matches


class FailedRails:
    def __init__(self):
        self.targets = {}
        self.seen = {}

    def update(self, sid, state, fresh):
        failed = state.get("failed_command")
        prior = self.targets.get(sid, {})
        active = dict(prior)
        if (failed and failed != state.get("deferred_alert")
                and failed != self.seen.get(sid) and state.get("error")):
            rail, target, revision, _ = failed
            active[rail] = (target, revision, state["error"])
            self.seen[sid] = failed
        if fresh and state.get("available") and not state.get("dirty") and not state.get("pending"):
            revision = state.get("measurement_revision",0)
            for rail,(target,after,_) in tuple(active.items()):
                if revision <= after:
                    continue
                measured = state.get("positions",{}).get(rail)
                command = state.get("confirmed_command")
                if matches(measured,target) or (command and command[0]==rail and command[2]>after
                                               and matches(measured,command[1])):
                    del active[rail]
        if active==prior:
            return None
        if active:
            self.targets[sid] = active
        else:
            self.targets.pop(sid,None)
        return active
