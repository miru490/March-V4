"""Actor choices within an externally authorized spending envelope.

All dispatch arithmetic uses integer millionths of the configured currency.
A reservation belongs to the account that made it, including across rollover.
The caller rechecks usage in the transaction that records the external hold.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import time

from march4.store import Denied

OPS = ('budget_policy',)
NAMES = ()
KINDS = ()
PROVIDERS = ('GPT', 'DS')
ACTORS = ('A', 'B')
SCALE = 1_000_000


def install(c):
    c.execute("""CREATE TABLE IF NOT EXISTS budget_policy (
        seq INTEGER PRIMARY KEY, actor TEXT NOT NULL CHECK(actor IN ('A','B')),
        provider TEXT NOT NULL CHECK(provider IN ('GPT','DS')),
        cycle TEXT NOT NULL, unit TEXT NOT NULL,
        self_limit INTEGER CHECK(self_limit IS NULL OR self_limit>=0),
        reserve INTEGER NOT NULL CHECK(reserve IN (0,1)),
        origin TEXT NOT NULL, posted REAL NOT NULL, UNIQUE(origin,provider))""")
    c.execute("""CREATE INDEX IF NOT EXISTS budget_choice_lookup
                 ON budget_policy(provider,cycle,unit,actor,seq)""")


def _money(value, exact=False):
    if type(value) not in (int, float):
        raise ValueError('numeric amount expected')
    amount = Decimal(str(value))
    if not amount.is_finite() or amount < 0:
        raise ValueError('non-negative amount expected')
    n = amount * SCALE
    if n >= 2**63 or (exact and n != int(n)):
        raise ValueError('currency precision')
    return int(n)


def _cycle(cfg, stamp):
    tz = timezone(timedelta(hours=cfg['utc']))
    at = datetime.fromtimestamp(stamp, tz)
    midnight = at.replace(hour=0, minute=0, second=0, microsecond=0)
    if cfg['cycle'] == 'month':
        end = (midnight.replace(day=1) + timedelta(days=32)).replace(day=1)
        label = at.strftime('%Y-%m')
    else:
        end = midnight + timedelta(days=1)
        label = at.strftime('%Y-%m-%d')
    return label, int(end.timestamp())


def _cfg(c):
    return json.loads(c.execute('SELECT settings FROM life').fetchone()[0])


def _policies(c, provider, period, unit):
    # A policy is a choice for just one accounting period. Earlier receipts stay intact.
    return {a: (limit, bool(keep)) for a, limit, keep in c.execute("""
        SELECT actor,self_limit,reserve FROM budget_policy
        WHERE seq IN (
            SELECT max(seq) FROM budget_policy
            WHERE provider=? AND cycle=? AND unit=? GROUP BY actor)""",
        (provider, period, unit))}


def return_reservations(c):
    """Count the next GPT frame only until a real call takes its place.

    A durable DS reservation binds one originating frame and turn. The SQL
    relation changes in the same write transaction as a hold, reprice,
    callback or terminal turn. It requires no change to existing data.
    """
    if not c.execute("select 1 from calls05 where provider='DS' limit 1").fetchone():
        return []
    return [dict(row) for row in c.execute("""
        select 'callback-'||d.id id, 'GPT' provider, d.actor, d.req, d.turn,
               'callback' stage, json_extract(a.data,'$.return_hold') hold, 'USD' unit
        from host_turn t join calls05 d on d.turn=t.op and d.actor=t.actor
        join wire05 w on w.req=d.req and w.turn=t.op
        join audit05 a on a.seq=(select max(z.seq) from audit05 z
            where z.kind='reserved' and z.ref=d.id)
        where t.phase='unknown' and d.provider='DS' and d.stage<>'blocked'
          and json_extract(a.data,'$.return_hold')>0
          and not exists(select 1 from calls05 g join wire05 n on n.req=g.req
            where n.turn=d.turn and n.step=w.step+1 and g.provider='GPT' and g.stage<>'blocked')
        order by d.rowid""")]


def usage(c, p, a, when, *, return_to=None):
    """Return the total when actor is empty, otherwise the actor's current spending room.

    In shared mode the two actor balances overlap. Never add them together.
    The personal limit includes amounts already spent or held. It cannot raise
    or override the sponsor's ceiling. Legacy profiles keep their original split.
    """
    if p not in PROVIDERS or a not in ('', None, 'A', 'B'):
        raise ValueError('invalid account')
    cfg = _cfg(c)
    provider = cfg[p]
    total = _money(provider['limit'])
    unit = provider['currency']
    cycle, renewal = _cycle(cfg, when)
    shared_mode = cfg.get('funding') == 'shared'
    choices = _policies(c, p, cycle, unit) if shared_mode else {}
    ledger = {person: (0, 0, 0) for person in ACTORS}
    for who, spent, holds, calls in c.execute("""
            SELECT actor,sum(CASE WHEN cycle=? THEN estimate ELSE 0 END),sum(hold),
                   sum(CASE WHEN cycle=? THEN 1 ELSE 0 END)
            FROM calls05 WHERE provider=? AND (cycle=? OR hold>0) GROUP BY actor""",
            (cycle, cycle, p, cycle)):
        if who not in ledger or spent < 0 or holds < 0:
            raise ValueError('invalid account evidence')
        ledger[who] = spent, holds, calls
    if p == 'GPT':
        for booking in return_reservations(c):
            if booking['turn'] == return_to:
                continue
            who = booking['actor']
            paid, reserved, calls = ledger[who]
            ledger[who] = paid, reserved + booking['hold'], calls
    spent, held, count = (sum(values) for values in zip(*ledger.values()))
    balance = max(0, total - spent - held)
    eligible = {z[0] for z in c.execute('SELECT actor FROM host_actor WHERE granted=1')}
    if p == 'DS':
        eligible.intersection_update(cfg['tools'])
        eligible.intersection_update(z[0] for z in c.execute('SELECT actor FROM gate WHERE enabled=1'))
    eligible.intersection_update(ACTORS)

    protected = {}
    seats = {}
    for who in ACTORS:
        limit, keep = choices.get(who, (None, True))
        used = ledger[who][0] + ledger[who][1]
        if shared_mode:
            seats[who] = total if limit is None else min(total, limit)
            # The protected tranche is spent first. Returning it does not credit
            # the ledger. A later request to protect it cannot reclaim prior use.
            floor = min(total // 10, seats[who]) if keep else 0
        else:
            pct = Decimal(str(provider['split']))
            seats[who] = int(Decimal(str(provider['limit'])) * (pct if who == 'A' else 100-pct) * 10_000)
            floor = seats[who]
        protected[who] = max(0, floor - used) if who in eligible else 0

    # A prior hold, a lower sponsor ceiling or a late opt-in can leave less
    # money than requested. Allocate only funds that actually remain.
    requested = sum(protected.values())
    if requested > balance:
        first = balance * protected['A'] // requested
        protected = {'A': first, 'B': balance - first}
    pool = balance - sum(protected.values()) if shared_mode else 0
    personal = None
    keep = False
    room = balance
    threshold = total
    if a:
        spent, held, count = ledger[a]
        personal, keep = choices.get(a, (None, True))
        threshold = seats[a]
        room = min(max(0, threshold - spent - held), pool + protected[a]) if a in eligible else 0
    return dict(estimate=spent, hold=held, calls=count, remaining=room,
                limit=threshold, period=cycle, unit=unit,
                mode='shared' if shared_mode else 'split', reset_at=renewal,
                protected=protected[a] if a else sum(protected.values()), shared=pool,
                reserve=keep, self_limit=personal, eligible=a in eligible if a else bool(eligible),
                enabled=bool((a in eligible if a else eligible) and total > 0))


def validate_action(x):
    if set(x) != {'op', 'provider', 'limit', 'reserve'} or x['op'] != 'budget_policy':
        raise ValueError('budget policy fields')
    if x['provider'] not in PROVIDERS or type(x['reserve']) is not bool:
        raise ValueError('budget policy values')
    if x['limit'] is not None:
        _money(x['limit'], exact=True)


def validate_batch(c, t, config, out):
    actions = [x for x in out.get('actions', ()) if x['op'] in OPS]
    if not actions:
        return None
    if _cfg(c).get('funding') != 'shared':
        return 'legacy_funding'
    if len({x['provider'] for x in actions}) != len(actions):
        return 'duplicate_budget_policy'
    return None


def apply(h, t, x):
    import authority
    from personal import receipt
    validate_action(x)
    c = h.db
    cfg = _cfg(c)
    if not c.in_transaction or cfg.get('funding') != 'shared' or t['actor'] not in ACTORS:
        raise Denied()
    actor, p = t['actor'], x['provider']
    limit = None if x['limit'] is None else _money(x['limit'], exact=True)
    stamp = time.time()
    # A delayed answer must never silently impose yesterday's choice on a new day.
    last = c.execute('SELECT issued FROM wire05 WHERE actor=? AND turn=? ORDER BY step DESC LIMIT 1',
                     (actor, t['op'])).fetchone()
    if not last:
        raise Denied('no current frame')
    cycle, _ = _cycle(cfg, last[0])
    if cycle != _cycle(cfg, stamp)[0]:
        raise Denied('budget period changed')
    change = c.execute("""INSERT INTO budget_policy
        (actor,provider,cycle,unit,self_limit,reserve,origin,posted)
        VALUES(?,?,?,?,?,?,?,?)""",
        (actor,p,cycle,cfg[p]['currency'],limit,int(x['reserve']),t['op'],stamp))
    receipt(c,t,'budget',p,change.lastrowid,'budget_policy')
    authority.audit(c,'budget_policy',actor,t['op'],dict(provider=p,cycle=cycle,seq=change.lastrowid))


def discover(c, t):
    if _cfg(c).get('funding') != 'shared':
        return {'budget':'查看本人可用金额、占用和账期。此档沿用旧固定分配。'}
    return {'budget':'查本人可用金额、占用和账期。普通轮结束时可用 budget_policy 自限或放回本人未用的保留额。'}


def view(c, a, when):
    """Only personal figures. No peer identity, activity, bills, or external credit."""
    if a not in ACTORS:
        raise Denied()
    info = {}
    for p in PROVIDERS:
        u = usage(c,p,a,when)
        circuit = c.execute('SELECT 1 FROM circuits WHERE provider=?',(p,)).fetchone()
        info[p] = dict(currency=u['unit'], period=u['period'], reset_at=u['reset_at'],
            seconds_left=max(0, u['reset_at'] - int(when)), enabled=u['enabled'],
            channel_stopped=bool(circuit), available=u['remaining']/SCALE,
            estimated=u['estimate']/SCALE, held=u['hold']/SCALE,
            protected=u['protected']/SCALE, reserve=u['reserve'],
            self_limit=None if u['self_limit'] is None else u['self_limit']/SCALE)
    info['policy'] = dict(mode=u['mode'], amounts='按各自原币估算，非供应商余额。可用额已扣当前支出、各期占用与他人保留。派发前重新核价。')
    if u['mode']=='shared':
        info['policy'].update(
            action={'op':'budget_policy','provider':'GPT','limit':None,'reserve':True},
            use='普通轮结束动作，provider 选 GPT 或 DS，同一服务每批一次。limit 是本人本期总额，原币非负数，最多六位小数。null 解除自限，0 本期不再用。GPT 自限用尽后本期可能无法再修改。',
            protection='各获准方默认先保留该服务总额的一成，用掉或占用就递减，余量共享。reserve=false 放回未用保留，true 只从剩余中恢复。不改变授权、不动他人已用金额。',
            duration='本期选择到期失效，不自动续用。未决继续占用。余额变化不生成新机会，不解除本人暂停。')
    return info


def hint(c, a, when):
    if a not in ACTORS:
        raise Denied()
    parts = []
    for p in PROVIDERS:
        u = usage(c,p,a,when)
        parts.append(f"{p} {u['remaining']/SCALE:.6f} {u['unit']}" if u['enabled'] else p+' 未开放')
    return ' 本期本人可用估算 '+ '、'.join(parts)+'。查 budget 了解占用、续期和本人选择。'
