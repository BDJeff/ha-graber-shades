"""Identity-neutral learning from actual attempts; no I/O or fixed assignments.

Common bounds limit memory, stalled connections and read-only exploration.
Room, motor, receiver name/address and host preferences never affect ranking.
"""
from collections import deque
from .allocation import diversion_cost
import math
import statistics
import time


class ReceiverBusy(ConnectionError):
    """Capacity deferral, not evidence of a failed radio path."""


class ReceiverDeferred(ReceiverBusy):
    """A route was reconsidered before a connection attempt began."""


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


class ReceiverPolicy:
    def __init__(self, *, clock=time.monotonic, window=1800, max_paths=512,
                 max_outcomes=24, probe_interval=600, signal_interval=300):
        if not number(signal_interval) or signal_interval<=0:
            raise ValueError("Signal interval must be positive and finite")
        self.clock, self.window, self.max_paths = clock, window, max_paths
        self.max_outcomes, self.probe_interval = max_outcomes, probe_interval
        self.cooldown_scale = 1.0
        self.signal_interval = signal_interval
        self.history, self.cooldowns, self.last_probe, self.active = {}, {}, {}, {}
        # Performance evidence never drives outage, probe, or timeout clocks.
        self.routes = {}
        self.route_limit = max(self.window, min(7 * 86400, max(8, self.max_outcomes * 4) * self.window))
        self.planned_probes = {}
        self.sample = lambda motor, source: None
        self.checking = set()
        from .breaker import CircuitBreaker
        self.breaker = CircuitBreaker(self)

    def _trim(self):
        now = self.clock()
        for key, events in list(self.history.items()):
            while events and now - events[0]['at'] > self.window:
                events.popleft()
            if not events:
                self.history.pop(key, None)
                self.cooldowns.pop(key, None)
        while len(self.history) > self.max_paths:
            key = min(self.history, key=lambda k: self.history[k][-1]['at'])
            self.history.pop(key)
            self.cooldowns.pop(key, None)
        shades = {key[0] for key in self.history}
        self.last_probe = {s: at for s, at in self.last_probe.items() if s in shades}
        self.active = {s: source for s, source in self.active.items() if (s, source) in self.history}
        self.planned_probes = {s: source for s, source in self.planned_probes.items() if s in shades}

    def _remember_route(self, key, event):
        self.routes.setdefault(key, deque(maxlen=self.max_outcomes)).append(event)
        if len(self.routes) > self.max_paths:
            oldest = min(self.routes, key=lambda k: self.routes[k][-1]["at"])
            del self.routes[oldest]

    def _route_evidence(self, shade):
        """Estimate the sampling interval from successful reads, not retries."""
        now = self.clock()
        by_path = {}
        for (motor, src), events in self.routes.items():
            if motor == shade:
                by_path[src] = [e for e in events if 0 <= now - e["at"] <= self.route_limit]
        stamps = sorted({e["at"] for rows in by_path.values() for e in rows if e["read"] and e["ok"]})
        gaps = [b - a for a, b in zip(stamps, stamps[1:])][-self.max_outcomes:]
        cadence = statistics.median(gaps) if gaps else self.window
        # Two typical intervals per e-fold. Bound stale evidence even after
        # long absences. A changing cadence must not extend incident timers.
        scale = min(self.route_limit / 4, 2 * max(self.window, cadence))
        return scale, {src: [e for e in rows if now - e["at"] <= 4 * scale]
                       for src, rows in by_path.items()}

    def routing_health(self, shade, source, evidence=None):
        """Pair performance only. Current failures override old route wins."""
        scale, paths = evidence or self._route_evidence(shade)
        events = paths.get(source, ())
        current = self.history.get((shade, source), ())
        if current and self.clock() - current[0]['at'] > self.window:
            self._trim()
            current = self.history.get((shade, source), ())
        if not events or current:
            return self.health(shade, source)
        # Only recent evidence determines readiness, isolation and priority.
        # Stale misses never put an idle path alongside a current failure.
        rank = self._score(shade, source, events, scale, paths.values(), historical=True)
        rank["ranking_group"] = 1
        rank["historical_only"] = True
        return rank

    def allocation_health(self, shade, source, evidence=None):
        """Demand-only overflow evidence. No change to health or scan timers."""
        current = self.routing_health(shade, source, evidence)
        if current["cooldown_seconds"] or (not current.get("historical_only") and
                (current["successes"] or current["failures"])):
            return current
        # A rarely selected path may go unobserved for many whole-motor
        # polls. Use its own observation cadence within the retained horizon.
        now = self.clock()
        events = [e for e in self.routes.get((shade, source), ())
                  if 0 <= now - e["at"] <= self.route_limit]
        wins = [e["at"] for e in events if e["ok"]]
        if len(wins) < 2 or not events[-1]["ok"]:
            return current
        span = (wins[-1] - wins[0]) / (len(wins) - 1)
        # At the retention boundary even a full history should contribute
        # about one observation. Avoid erasing a burst of successful reads
        # just because normal polling switched to a different receiver.
        decay = self.route_limit / math.log1p(self.max_outcomes)
        scale = min(self.route_limit, max(decay, 2 * span, self.window))
        old = self._score(shade, source, events, scale, [events], historical=True)
        # An isolated lucky win, a losing record or negligible remaining
        # evidence must not justify sending a movement for exploration.
        if old["effective_samples"] < 1 or old["success_probability"] <= .5:
            return current
        old["historical_only"] = True
        return old

    def _observe(self, shade, source, ok, *, elapsed=None, connect_seconds=None,
                 read=False, timed_out=False, connection_established=None, fallback=False, load=1, setup_failure=False, probe=False):
        self._trim()
        now = self.clock()
        if read and (source != self.active.get(shade) or source == self.planned_probes.get(shade)):
            self.last_probe[shade] = now  # Actual attempt, never a route preview.
            self.planned_probes.pop(shade, None)
        event = {'at': now, 'load': load, 'ok': ok, 'fallback': bool(ok and fallback), 'read': bool(read), 'timed_out': bool(timed_out and connection_established is not True),
                 'connection_established': bool(ok) if connection_established is None else connection_established is True,
                 'elapsed': max(.001, elapsed) if number(elapsed) and elapsed >= 0 else None,
                 'connect_seconds': max(.001, connect_seconds) if number(connect_seconds) and connect_seconds >= 0 else None}
        key = shade, source
        events = self.history.setdefault(key, deque(maxlen=self.max_outcomes))
        events.append(event)
        if setup_failure and not read and not ok:
            event["setup_failure"] = True
        if read:
            from .path_reference import assess, signal
            sample = self.sample(shade, source)
            if sample and signal(sample[0]) and 0 <= now-sample[1] <= self.signal_interval:
                event["rssi"] = sample[0]
            if probe:
                event["probe"] = True
            assess(self, shade, source, event)
        self._remember_route(key, event)
        self.breaker.observe(source, shade, event)
        if event.get("setup_failure"):
            self.breaker.setup_miss(source, shade, now)
        if ok:
            getattr(self, "_deferred_checks", {}).pop(source, None)
            self.cooldowns.pop(key, None)
            if self.breaker.state(source)=="normal":
                self.active[shade] = source
        else:
            streak = 0
            for e in reversed(events):
                if e['ok']: break
                streak += 1
            self.cooldowns[key] = now + self.cooldown_scale * min(60 * 2 ** min(streak - 1, 3), 300)
        self._trim()

    def success(self, shade, source, **metrics):
        self._observe(shade, source, True, **metrics)

    def failure(self, shade, source, **metrics):
        self._observe(shade, source, False, **metrics)

    def outage(self, source):
        """Return None for normal paths, or seconds before a single read may test recovery."""
        now = self.clock()
        rows = [(e, sid) for (sid, src), events in self.history.items() if src == source
                for e in events if 0 <= now-e['at'] <= self.window]
        last_good = max((e['at'] for e, _ in rows if e['ok'] or e.get('connection_established')), default=-math.inf)
        failed = [(e, sid) for e, sid in rows if e['at'] > last_good and not e['ok'] and not e.get('path_only')
                  and not e.get('connection_established') and (e.get('timed_out') or e.get('connect_seconds') is not None)]
        # Require a cross-motor streak and independent evidence the motors are reachable.
        if len(failed) < 4 or len({sid for _, sid in failed}) < 2:
            return None
        motors = {sid for _, sid in failed}
        if not any(e['ok'] and now-e['at'] <= self.window for (sid, src), events in self.history.items()
                   if src != source and sid in motors for e in events):
            return None
        costs = [e['connect_seconds'] for e, _ in failed if e.get('connect_seconds')]
        delay = min(self.signal_interval, max(5., statistics.median(costs) if costs else self.signal_interval/4)
                    * 2**min(6, len(failed)-3))
        return max(0., max(e['at'] for e, _ in failed)+delay-now)

    def read_delay(self, rows, attempted=(), ceiling=0):
        """Wait once for a blocked link, bounded by one maximum connection budget.

        Only outage() blocks an ordinary read on time alone. Soft ranking
        penalties, reserved probes and isolated radios are not wake-up timers.
        """
        bound = min(45., self.signal_interval, ceiling or 45.)
        delays = []
        for row in rows:
            source = row["source"]
            if source in attempted or source in self.checking or self.breaker.isolated(source):
                continue
            delay = self.outage(source)
            if delay is not None and 0 < delay <= bound:
                delays.append(delay)
        return min(delays, default=None)

    def allowed(self, source, read):
        if self.breaker.isolated(source):
            return False
        gap = self.outage(source)
        return gap is None or (read and not gap and source not in self.checking)

    def dispatchable(self, row):
        # Recheck queued work. Only the owner of the due GET may proceed.
        if self.breaker.isolated(row["source"]):
            return False
        gap = self.outage(row["source"])
        return gap is None or (row.get("_outage_probe", False) and gap == 0)

    def remaining(self, shade, source):
        return max(0., self.cooldowns.get((shade, source), 0) - self.clock())

    def health(self, shade, source):
        self._trim()
        events = self.history.get((shade, source), ())
        return self._score(shade, source, events, self.window,
                           (rows for (motor, _), rows in self.history.items() if motor == shade))

    def _score(self, shade, source, events, scale, paths, *, historical=False):
        wins = sum(e['ok'] for e in events)
        now = self.clock()
        weights = [math.exp(-max(0., now-e['at']) / scale) for e in events]
        if historical:
            # A rescue proves reachability but has no first-attempt comparison.
            # Discount that observation for ranking only, never for safety.
            weights = [w / 2 if e.get("fallback") else w for e, w in zip(events, weights)]
        count = sum(weights)
        weighted_wins = sum(w for e, w in zip(events, weights) if e['ok'])
        def durations(rows):
            reads = [(e['elapsed'], e['at']) for e in rows if e['read'] and e['elapsed'] is not None]
            return reads or [(e['connect_seconds'], e['at']) for e in rows if e['connect_seconds'] is not None]
        values = durations(events)
        weighted = [(v, math.exp(-max(0., now-at) / scale)) for v, at in values]
        # Movement travel/settling time is motor work, not proxy performance.
        duration_count = sum(w for _, w in weighted)
        latency = sum(v*w for v,w in weighted)/duration_count if duration_count else None
        probability = (weighted_wins + 1) / (count + 2)
        # Approximate 90% Wilson bounds keep a single success from pretending
        # to establish reliability. Decay reduces effective evidence with age.
        z = 1.645
        if count:
            rate = weighted_wins/count
            center = (rate+z*z/(2*count))/(1+z*z/count)
            radius = z*math.sqrt(rate*(1-rate)/count+z*z/(4*count*count))/(1+z*z/count)
            p_low, p_high = max(0.,center-radius), min(1.,center+radius)
            if not weighted_wins:
                p_low = 0.  # Exact zero; avoid roundoff creating a finite upper cost.
            if weighted_wins == count:
                p_high = 1.
        else:
            p_low, p_high = 0., 1.
        pool = [v for rows in paths for v, _ in durations(rows)]
        pooled_variance = statistics.variance(pool) if len(pool)>1 else (latency or 0.)**2
        if latency is not None:
            variance = sum(w*(v-latency)**2 for v,w in weighted)/duration_count
            # One pooled variance contribution regularizes sparse/constant
            # timings using this motor's actual cross-path variability.
            error = z*math.sqrt((variance+pooled_variance/max(1.,duration_count))/max(1.,duration_count))
            lower = max(0.,latency-error)/p_high
            upper = (latency+error)/p_low if p_low>0 else float('inf')
        else:
            lower, upper = 0., float('inf')
        fallback_tier = (0 if events and events[-1]['ok'] else
                         1 if wins else 3 if events else 2)
        return {'successes': wins, 'failures': len(events) - wins,
                'fallback_tier': fallback_tier,
                'ranking_group': 0 if wins else 2 if events else 1,
                'success_probability': probability, 'mean_seconds': latency,
                'expected_seconds': latency / probability if latency is not None else None,
                'cost_lower': lower, 'cost_upper': upper if math.isfinite(upper) else None, 'effective_samples': count,
                'last_attempt': events[-1]['at'] if events else None,
                'last_ok': events[-1]['ok'] if events else None,
                'cooldown_seconds': self.remaining(shade, source)}

    def link_samples(self, shade, source, load):
        # Compare like-for-like sessions. Unknown historical load is solo.
        now = self.clock()
        events = [e for e in self.history.get((shade, source), ())
                  if 0 <= now-e["at"] <= self.window and (load is None or e.get("load", 1) == load)]
        wins = [e["connect_seconds"] for e in events if e.get("connection_established", e["ok"])
                and e.get("connect_seconds") is not None]
        return events, wins

    def connect_timeout(self, shade, source, load=None):
        return self.deadline(*self.link_samples(shade, source, load), warmup=load is not None)

    @staticmethod
    def deadline(events, wins, *, warmup):
        """Learn link timing separately from the later GATT operation result.

        A connected operation can later fail its position read; that still
        proves the link latency, without proving a working command path.
        Existing path-specific 5..45s bounds and 15s empty bootstrap remain.
        Unrelated motors do not inflate one another's deadlines.
        """
        base = max(5., min(45., max(wins)*2+2)) if wins else 15.
        if warmup and len(wins) < 2:
            base = max(base, 15.)
        for event in reversed(events):
            if event['ok']:
                break
            if event['timed_out'] and event['connect_seconds'] is not None:
                base = max(base, min(45.,event['connect_seconds']*1.5+2))
        return base

    def proven_movement(self, source, row, health):
        """A movement may borrow capacity only on a demonstrated motor link."""
        if (not self.allowed(source, False) or not health["successes"]
                or health["cooldown_seconds"] or not health["last_ok"]):
            return False
        if self.breaker.state(source) == "normal":
            return not health.get("historical_only") or row.get("rssi") is not None
        # A receiver-wide warning still limits capacity. Exception only for
        # current, net-positive pair history with a recent advertisement.
        age = row.get("sample_age")
        return (self.breaker.state(source) == "degraded"
                and health["ranking_group"] == 0 and not health.get("historical_only")
                and health["successes"] > health["failures"] and health["success_probability"] > .5
                and number(age) and 0 <= age <= self.signal_interval * 2
                and number(row.get("rssi")) and -127 <= row["rssi"] < 0)

    def order(self, shade, candidates, *, read=False, explore=True):
        """Rank paths using uncertainty, current recovery and fresh radio data.

        Ordinary reads occasionally revisit untried/stale alternatives. Movements
        never explore. Receiver-wide outages are tested only by reads.
        """
        self._trim()
        if read:
            self.planned_probes.pop(shade, None)
        rows = {}
        for item in candidates:
            row = dict(item) if isinstance(item, dict) else {'source': item[0], 'rssi': item[1], 'sample_age': 0}
            rows.setdefault(row['source'], row)
        rows = {src: row for src, row in rows.items() if self.allowed(src, read)}
        if not rows: return []
        evidence = self._route_evidence(shade)
        health = {s: self.routing_health(shade, s, evidence) for s in rows}
        # A sparse poll window can contain only a single miss. Compare the
        # established link using decayed pair evidence, including the miss,
        # without relaxing receiver health, cooldowns or fallback eligibility.
        scale, paths = evidence
        for src, recent in health.items():
            if (recent["ranking_group"] == 0 or recent["cooldown_seconds"]
                    or (recent["ranking_group"] == 2 and recent["failures"] != 1)
                    or self.breaker.state(src) != "normal"
                    or self.outage(src) is not None):
                continue
            history = [e for e in self.routes.get((shade, src), ())
                       if 0 <= self.clock()-e["at"] <= self.route_limit]
            if len(history) < 2 or not (history[-1]["ok"] or history[-2]["ok"]):
                continue
            # Let the same motor's demonstrated sampling cadence determine
            # the memory length. Grow sublinearly so dense bursts age out.
            times = [e["at"] for e in history if e["read"] and e["ok"]]
            gaps = [b-a for a,b in zip(times,times[1:]) if b>a]
            if not gaps:
                continue
            cadence = statistics.median(gaps[-math.ceil(math.sqrt(len(gaps))):])
            memory = min(self.route_limit / 4, max(scale, cadence * math.sqrt(len(times))))
            if self.clock() - history[-1]["at"] > memory:
                continue
            prior = self._score(shade, src, history, memory, paths.values(), historical=True)
            # Require more than one effective win beyond the weighted failures.
            weight = prior["effective_samples"]
            margin = (2 * prior["success_probability"] - 1) * (weight + 2)
            if margin > 1:
                prior["ranking_group"] = 0
                health[src] = prior
        def ready(s):
            return not health[s]['cooldown_seconds'] and (rows[s].get('available', True) is not False or rows[s].get('queueable', False))
        signals = [r['rssi'] for r in rows.values() if number(r.get('rssi')) and -127<=r['rssi']<0]
        spread = max(signals)-min(signals) if signals else 0.
        # Avoid letting one distant receiver magnify tiny historical differences.
        span = spread
        if len(signals) >= 4:
            q1, _, q3 = statistics.quantiles(signals, method="inclusive")
            span = q3 - q1 or spread
        def signal(s):
            value = rows[s].get('rssi')
            age = rows[s].get('sample_age')
            if not number(value) or not -127<=value<0:
                return -float('inf')
            if not number(age) or age<0:
                return -float('inf')
            # No fixed dBm preference or cutoff. Age uncertainty is scaled by
            # the observed signal spread and the configured sampling cadence.
            uncertainty = span / 2 if health[s]["ranking_group"] == 1 else spread
            return value-uncertainty*age/(age+self.signal_interval)
        def group(s):
            h, row = health[s], rows[s]
            # Cooldown excludes a fresh failure while it is still relevant.
            # Afterward compare ALL demonstrated paths using their uncertainty
            # and signal, rather than letting one lucky latest read veto a
            # stronger path with several successes and one transient failure.
            # Never-successful paths remain exploratory/last-resort choices.
            evidence = h['ranking_group']
            usable = (row.get('available', True) is not False
                      or row.get('queueable', False))
            # Cooldown prefers a healthy demonstrated alternative. If none
            # remains, recover through a usable demonstrated path before
            # spending demand latency exploring unproven receivers. Cooldown
            # has always been soft when alternatives are exhausted; keep each
            # actual attempt bounded and leave pre-write/no-replay rules alone.
            recovery = usable and h['successes'] > 0
            return not (ready(s) or recovery), evidence, bool(h['cooldown_seconds'])
        def queue_delay(s):
            delay = rows[s].get('queue_seconds', 0.)
            return max(0., delay) if number(delay) else 0.
        # Within the idle group blend sparse pair evidence with signal. The
        # symmetric prior shrinks sparse/old results toward neutral. Compare
        # service times to this motor's observed typical time, including queue.
        times = [h["mean_seconds"] for h in health.values() if h["mean_seconds"]]
        typical = statistics.median(times) if times else None
        def historical_bonus(s):
            h = health[s]
            if h["ranking_group"] != 1:
                return 0.
            # One neutral observation of prior weight. Reliability and
            # relative time are both bounded, with no fixed RSSI threshold.
            n = h["effective_samples"]
            confidence = n / (1 + n)
            reliability = (2 * h["success_probability"] - 1) * (2 + n) / (1 + n)
            elapsed = h["mean_seconds"]
            speed = 0.
            if typical and elapsed:
                speed = confidence * max(-1., (typical - elapsed) / typical)
            delay = queue_delay(s)
            queue = delay / (delay + (typical or self.connect_timeout(shade,s))) if delay else 0.
            # Repeated misses without a single win erode trust in a
            # strong signal across the full observed range. A mixed
            # record only adjusts within the typical signal range.
            if h["failures"] and not h["successes"]:
                reliability = math.expm1(-n)
                return spread * reliability + span * (2 * min(0., speed) - queue)
            return span * (reliability + speed - queue)
        def radio_rank(s):
            age = rows[s].get('sample_age')
            bonus = historical_bonus(s)
            return (-(signal(s) + bonus), -bonus, rows[s].get('load',0),
                    age if number(age) and age>=0 else float('inf'),
                    health[s]['expected_seconds'] if health[s]['expected_seconds'] is not None else float('inf'))
        ordered = []
        for bucket in sorted({group(s) for s in rows}):
            remaining = [s for s in rows if group(s)==bucket]
            while remaining:
                # Eliminate demonstrably slower paths, not paths separated by
                # noisy point estimates. A non-transitive pairwise comparator
                # is deliberately avoided: this frontier is deterministic.
                cost = lambda s,k: queue_delay(s)+(health[s][k] if health[s][k] is not None else float('inf'))*(1+max(0.,rows[s].get('load',0)))
                best_upper = min(cost(s,'cost_upper') for s in remaining)
                frontier = [s for s in remaining if cost(s,'cost_lower')<=best_upper]
                idle_history = bucket[1] == 1 and span > 0 and any(
                    health[s]["effective_samples"] for s in remaining)
                if not idle_history and any(queue_delay(s) for s in remaining):
                    # Once a path has actual queued work, compare observed
                    # completion cost before signal strength within its evidence
                    # group. An unproven receiver does not displace a working
                    # route merely because it currently has no work.
                    preferred = min(frontier, key=radio_rank)
                    def completion(s):
                        service = health[s]['expected_seconds']
                        cost = service if service is not None else self.connect_timeout(shade,s)
                        if not read and s != preferred:
                            cost = diversion_cost(cost, health[s], rows[s],
                                health[preferred], rows[preferred], self.signal_interval)
                        return queue_delay(s) + cost
                    selected = min(frontier,key=lambda s:(completion(s),radio_rank(s)))
                else:
                    selected = min(frontier,key=radio_rank)
                ordered.append(selected);remaining.remove(selected)
        now = self.clock()
        if read and explore and now - self.last_probe.get(shade, -float('inf')) >= self.probe_interval:
            alternatives = [s for s in ordered[1:] if ready(s) and
                            (health[s]['last_attempt'] is None or now - health[s]['last_attempt'] >= self.probe_interval)]
            if alternatives and any(h['successes'] for h in health.values()):
                probe = min(alternatives, key=lambda s: (
                    health[s]['last_attempt'] if health[s]['last_attempt'] is not None else -float('inf'), radio_rank(s)))
                ordered.remove(probe);ordered.insert(0, probe)
                self.planned_probes[shade] = probe
        # A due outage probe must never displace a usable demand path.
        def penalty(src):
            degraded = self.breaker.state(src) == "degraded"
            if degraded and not read and self.proven_movement(src,rows[src],health[src]):
                degraded = False
            return self.outage(src) is not None, degraded
        ordered = sorted(ordered, key=penalty)
        if not read and len(ordered) > 1:
            self._avoid_slow_failure(shade, ordered, rows, health, queue_delay)
        return ordered

    def _avoid_slow_failure(self, shade, ordered, rows, health, queue_delay):
        """Prefer a proven alternative when its wait fits within observed losses."""
        now = self.clock()

        def loss(src):
            # Only the current window. Each subsequent success halves
            # the weight of earlier failures, including pre-write GATT stalls.
            weight = 1.
            for event in reversed(self.history.get((shade, src), ())):
                age = now - event["at"]
                if not 0 <= age < self.window:
                    continue
                if not event["ok"]:
                    return weight * (1 - age / self.window) * (event.get("elapsed") or 0.)
                weight *= .5
            return 0.

        first = ordered[0]
        risk = loss(first)
        if not risk or not health[first]["successes"]:
            return
        # Compare with the cost of losing another attempt. Do not promote
        # unknown links, stale signals, blocked receivers or speculative capacity.
        best = queue_delay(first) + risk
        chosen = first
        for src in ordered[1:]:
            row = rows[src]
            age = row.get("sample_age")
            if (not (row.get("available") or row.get("queueable"))
                    or not number(age) or not 0 <= age <= 2 * self.signal_interval
                    or not number(row.get("rssi")) or not -127 <= row["rssi"] < 0
                    or self.breaker.state(src) != "normal"
                    or not self.proven_movement(src, row, health[src])):
                continue
            wins = [e["elapsed"] for e in self.history.get((shade, src), ())
                    if 0 <= now - e["at"] < self.window and e["ok"] and e.get("elapsed")]
            if not wins:
                continue
            cost = queue_delay(src) + statistics.median(wins) + loss(src)
            if cost < best:
                best, chosen = cost, src
        if chosen != first:
            ordered.remove(chosen)
            ordered.insert(0, chosen)

    def probe_source(self, shade, candidates):
        """Choose one due read-only experiment AFTER demand work has succeeded."""
        now = self.clock()
        testing = [r for r in candidates if self.breaker.due(r["source"])
                   and r.get("available", True) and not r.get("load")
                   and number(r.get("sample_age")) and 0 <= r["sample_age"] <= self.signal_interval]
        if testing:
            return min(testing, key=lambda r: self.breaker.incidents[r["source"]]["due"])["source"]
        due = [r for r in candidates if self.outage(r['source']) == 0 and self.allowed(r['source'], True)
               and r.get('available', True) is not False]
        if due:
            return max(due, key=lambda r: (self.health(shade, r['source'])['successes'],
                                          r.get('rssi') or -128))['source']
        if now - self.last_probe.get(shade, -float('inf')) < self.probe_interval:
            return None
        rows = {r['source']: r for r in candidates}
        order = self.order(shade, candidates, explore=False)
        if not order or not any(self.health(shade, s)['successes'] for s in order):
            return None
        alternatives = [s for s in order if s != self.active.get(shade)
                        and rows[s].get('available', True) is not False
                        and not self.remaining(shade, s)
                        and (self.health(shade, s)['last_attempt'] is None
                             or now-self.health(shade, s)['last_attempt'] >= self.probe_interval)]
        if not alternatives:
            return None
        return min(alternatives, key=lambda s: (
            self.health(shade, s)['last_attempt'] if self.health(shade, s)['last_attempt'] is not None else -float('inf'),
            order.index(s)))

    def attempts(self, shade, provide, *, read=False, allocation=None):
        """Re-rank live in-memory candidates after each safe failed attempt.

        The initial discovered inventory bounds the operation. A source is
        yielded once at most; new/removed sources are reconciled next operation.
        Read exploration is separate from delivering a demanded measurement.
        """
        remaining = {r['source'] for r in provide()}
        deferred = set()
        budget = len(remaining)*len(remaining)
        while remaining:
            rows = [r for r in provide() if r['source'] in remaining]
            if not rows:
                return
            choices = [r for r in rows if r['source'] not in deferred] or rows
            order = self.order(shade, choices, read=read, explore=False)
            if not order:
                order = self.order(shade, rows, read=read, explore=False)
                if not order:
                    return
                choices = rows
            chosen = order[0]
            if allocation and not read and allocation[0] in (None, chosen) and allocation[1] in order:
                alt = allocation[1]
                candidate = next(r for r in choices if r["source"] == alt)
                health = self.allocation_health(shade, alt)
                if candidate.get("available") and self.proven_movement(alt, candidate, health):
                    chosen = alt
                    candidate["_allocated"] = True
            allocation = None  # Never constrain retries or the next command.
            row = next(r for r in choices if r['source'] == chosen)
            # A deferred path returns after a real attempt, not an immediate
            # pivot back within this same selection round.
            row['_untried'] = frozenset(r['source'] for r in choices)
            row['_can_defer'] = budget > 0
            probe = self.outage(row['source']) is not None
            row["_outage_probe"] = probe
            if probe:
                self.checking.add(row['source'])
            try:
                yield row
            finally:
                if probe:
                    self.checking.discard(row['source'])
            if row.pop('_deferred',False) and budget > 0:
                # Capacity changes before dispatch are not radio attempts. Keep
                # that path eligible if the alternative subsequently fails.
                deferred.add(row['source'])
                redirect = row.pop("_redirect", None)
                if redirect is not None:
                    # Recheck live permissions and capacity after releasing the old queue.
                    allocation = (None, redirect)
                budget -= 1
            else:
                remaining.remove(row['source'])
                deferred.clear()

    def should_defer(self, shade, source, row, provide):
        if not row.get('_can_defer',False):
            return False
        rows = [r for r in provide() if r['source'] in row['_untried']]
        if row.get("_allocated") and any(r["source"] == source and r["available"] for r in rows):
            return False
        order = self.order(shade, rows, explore=False)
        if order and order[0] != source:
            alternative = next(r for r in rows if r['source'] == order[0])
            return alternative.get('available',True) is not False
        return False

    def export(self, wall):
        self._trim()
        now = self.clock()
        return {'version': 1, 'breaker': self.breaker.export(wall), 'events': [dict(e, shade=s, source=p, at=wall - (now-e['at']))
                for (s, p), events in self.history.items() for e in events],
                'routes': [dict(e, shade=s, source=p, at=wall-(now-e['at']))
                           for (s,p), entries in self.routes.items() for e in entries
                           if 0 <= now-e['at'] <= self.route_limit],
                'probes': [{'shade': s, 'at': wall-(now-at)} for s, at in self.last_probe.items()]}

    def restore(self, saved, wall, allowed_shades):
        """Retain real age across restarts; reject malformed/future/stale data."""
        if not isinstance(saved, dict) or saved.get('version') != 1: return
        self.breaker.restore(saved.get('breaker'), wall, allowed_shades)
        now = self.clock();rows = saved.get('events', [])
        if not isinstance(rows, list): return
        # Restore each history independently. Old files contain only events.
        route_rows = saved.get("routes", rows)
        if not isinstance(route_rows, list):
            route_rows = rows
        for key, event in self._validated(route_rows, wall, now, allowed_shades, self.route_limit):
            self._remember_route(key, event)
        for key, event in self._validated(rows, wall, now, allowed_shades, self.window):
            self.history.setdefault(key, deque(maxlen=self.max_outcomes)).append(event)
            if event["ok"]:
                self.active[key[0]] = key[1]
        for key, events in self.history.items():
            streak = 0
            for e in reversed(events):
                if e['ok']: break
                streak += 1
            if streak: self.cooldowns[key] = events[-1]['at'] + min(60*2**min(streak-1,3),300)
        probes = saved.get('probes', [])
        for e in probes if isinstance(probes, list) else []:
            if isinstance(e, dict) and isinstance(e.get('shade'),str) and e['shade'] in allowed_shades and number(e.get('at')) and 0 <= wall-e['at'] <= self.window:
                self.last_probe[e['shade']] = now-(wall-e['at'])
        self._trim()

    def _validated(self, rows, wall, now, allowed_shades, horizon):
        valid = []
        for e in rows[-self.max_paths*self.max_outcomes:]:
            if not isinstance(e, dict): continue
            s, p, at = e.get('shade'), e.get('source'), e.get('at')
            if (not isinstance(s, str) or s not in allowed_shades or not isinstance(p, str) or not p
                    or not number(at) or not 0 <= wall-at <= horizon or type(e.get('ok')) is not bool
                    or type(e.get('read')) is not bool or type(e.get('timed_out')) is not bool): continue
            if any(e.get(k) is not None and (not number(e[k]) or e[k] < 0) for k in ['elapsed','connect_seconds']): continue
            if e.get('connection_established') is not None and type(e['connection_established']) is not bool: continue
            valid.append(e)
        for e in sorted(valid, key=lambda e:e['at']):
            key = e['shade'], e['source']
            event = {k:e.get(k) for k in ['ok','read','timed_out','elapsed','connect_seconds']}
            event['connection_established'] = e.get('connection_established',e['ok'])
            event['fallback'] = e['ok'] and e.get('fallback') is True
            load = e.get('load', 1)
            event['load'] = load if type(load) is int and load > 0 else 1
            if e.get("setup_failure") is True and not (event["read"] or event["ok"]):
                event["setup_failure"] = True
            event['at'] = now-(wall-e['at'])
            from .path_reference import signal
            if signal(e.get("rssi")):
                event["rssi"] = e["rssi"]
            if e.get("path_only") is True and event["read"] and not event["ok"]:
                event["path_only"] = True
            if e.get("probe") is True and event["read"]:
                event["probe"] = True
            yield key, event
