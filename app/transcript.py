"""Shared transcript over the original visitor mailbox and one A outbox.

The message bodies have a single owner. The UI and the actor get projections
of the same committed events. Reading the actor view never spends a visitor's
display receipt. No dependency on a window, a live connector, or the archive.
"""
from contextlib import closing
import json
import time
import uuid

import letterguard
import localmail as mail
from march4.store import Denied, canonical, digest, open_existing, write


def _exists(db):
    return bool(db.execute(
        "SELECT 1 FROM main.sqlite_master WHERE type='table' AND name='dialogue_out'"
    ).fetchone())


def _create(db):
    if _exists(db):
        return
    mail._install_threads(db)
    db.execute("""CREATE TABLE dialogue_out(
        id TEXT PRIMARY KEY NOT NULL,
        peer TEXT NOT NULL,
        actor TEXT NOT NULL CHECK(actor='A'),
        thread TEXT NOT NULL,
        op TEXT UNIQUE NOT NULL REFERENCES host_turn(op),
        request TEXT UNIQUE NOT NULL REFERENCES model_request(request_id),
        reply_to TEXT REFERENCES desk_in(delivery),
        body TEXT NOT NULL,
        basis TEXT NOT NULL,
        proof TEXT NOT NULL,
        created INTEGER NOT NULL CHECK(created IN (0,1)),
        allowed INTEGER NOT NULL CHECK(allowed IN (0,1)),
        seen INTEGER,
        FOREIGN KEY(peer,actor,thread) REFERENCES desk_thread(peer,actor,id)
    )""")
    db.execute("CREATE INDEX dialogue_by_thread ON dialogue_out(peer,thread)")
    # Revoking a grant must survive a later re-grant, including before display.
    db.execute("""CREATE TRIGGER dialogue_disable AFTER UPDATE OF settings ON life
        WHEN json_extract(NEW.settings,'$.chat') IS NOT 1
        BEGIN UPDATE dialogue_out SET allowed=0 WHERE allowed=1; END""")
    db.execute("""CREATE TRIGGER dialogue_revoke AFTER UPDATE OF granted ON host_actor
        WHEN NEW.actor='A' AND NEW.granted<>1
        BEGIN UPDATE dialogue_out SET allowed=0 WHERE allowed=1; END""")
    db.execute("""CREATE TRIGGER dialogue_unbind AFTER UPDATE OF live ON desk_peer
        WHEN NEW.live<>1
        BEGIN UPDATE dialogue_out SET allowed=0 WHERE peer=NEW.id AND allowed=1; END""")
    db.execute("""CREATE TRIGGER dialogue_keep BEFORE UPDATE OF id,peer,actor,thread,
        op,request,reply_to,body,basis,proof,created ON dialogue_out
        BEGIN SELECT RAISE(ABORT,'immutable message'); END""")


def _check(db, actor):
    if actor != 'A' or not db.execute("""SELECT 1 FROM life,host_actor a
        WHERE a.actor='A' AND a.granted=1 AND life.mode IN ('live','synthetic')
          AND json_extract(life.settings,'$.chat')=1""").fetchone():
        raise Denied('对话不可用')


def _scope(db,t):
    _check(db,t['actor'])
    turn=db.execute("""SELECT t.delivery FROM host_turn t JOIN host_actor a
        ON t.actor=a.actor AND t.revision=a.revision
        WHERE t.op=? AND t.actor='A' AND t.phase='unknown'""",(t['op'],)).fetchone()
    if not turn or turn[0]!=t['delivery']:
        raise Denied('对话已过期')
    if turn[0] and db.execute('SELECT 1 FROM desk_in WHERE delivery=?',(turn[0],)).fetchone():
        binding=mail.thread_for(db,turn[0])
        if not binding or not db.execute("""SELECT 1 FROM desk_in
             WHERE delivery=? AND actor='A' AND allowed=1""",(turn[0],)).fetchone():
            raise Denied('来信授权已更改')
        return binding
    peers=db.execute('SELECT id FROM desk_peer WHERE live=1 LIMIT 2').fetchall()
    if len(peers)!=1:
        raise Denied('访客身份不明确')
    return peers[0][0],None


def _scope_thread(db,t,thread):
    peer,bound=_scope(db,t)
    if bound is not None and bound!=thread:
        raise Denied('仅允许本对话')
    mail._require_thread(db,peer,thread)
    return peer


def _proof(peer,thread,mid,op,req,target,body,basis,created):
    return digest(['dialogue',peer,thread,mid,op,req,target,body,basis,created])


def _sendable_title(raw):
    try:
        title=mail._title(raw)
        if letterguard.sendable(title):
            return title
    except (TypeError, ValueError):
        pass
    return '对话'


def _signature(peer,thread,item):
    return digest([peer,thread,item['id'],item['side'],item['text'],item['at'],item['reply_to']])


def _entry(mid,side,body,at,progress='',target=None):
    return dict(id=mid,side=side,text=body,at=int(at) if at is not None else None,
                progress=progress,reply_to=target)


def _post_rows(db,peer,thread,*,seen_only=False):
    if not _exists(db):
        return []
    return db.execute("""SELECT s.*,a.seq,a.wall FROM dialogue_out s
        JOIN host_turn t ON t.op=s.op AND t.actor='A' AND t.phase='applied'
        JOIN model_request r ON r.turn=s.op AND r.request_id=s.request AND r.state='applied'
        JOIN calls05 x ON x.req=r.request_id AND x.turn=t.op AND x.actor='A'
          AND x.stage='settled' AND x.provider='GPT'
        JOIN applied05 z ON z.req=s.request AND z.decision='applied'
        JOIN audit05 a ON a.kind='commit' AND a.actor='A' AND a.ref=x.id
        WHERE s.peer=? AND s.actor='A' AND s.thread=? AND (?=0 OR s.seen IS NOT NULL)""",
        (peer,thread,int(seen_only))).fetchall()


def _messages(db,peer,thread,*,for_user=False):
    """Materialize one logical file in commit order, checking references forward only.

    A ref can only be satisfied by an earlier item in the current file. This
    bounds verification even if a stale record refers back to itself.
    """
    rows=db.execute(f"""SELECT i.delivery,i.event,i.body,i.arrived,i.allowed,i.ack,i.pos,
        a.seq AS received,ev.fingerprint AS source_hash,o.body AS response,o.seen,o.op,o.request,b.seq AS committed,
        coalesce(b.wall,z.wall) AS issued,s.answer_hash,w.refs,
        r.state='applied' AND t.phase='applied' AND x.stage='settled'
            AND z.decision='applied' AND ev.letter_id=i.delivery AS accepted
        FROM {mail._mail(db)} i LEFT JOIN audit05 a ON a.kind='inbox'
          AND a.actor='A' AND a.ref=i.delivery
        LEFT JOIN desk_out o ON o.delivery=i.delivery AND o.actor='A'
          AND o.peer=i.peer AND o.op=i.ack
        LEFT JOIN local_seen04 s ON s.delivery=i.delivery AND s.op=o.op
          AND s.actor=i.actor AND s.peer=i.peer
        LEFT JOIN host_turn t ON t.op=o.op AND t.actor='A'
        LEFT JOIN model_request r ON r.turn=t.op AND r.request_id=o.request
        LEFT JOIN wire05 w ON w.req=r.request_id AND w.actor=i.actor AND w.turn=t.op
        LEFT JOIN calls05 x ON x.req=r.request_id AND x.turn=t.op AND x.actor='A'
          AND x.provider='GPT'
        LEFT JOIN audit05 b ON b.kind='commit' AND b.actor='A' AND b.ref=x.id
        LEFT JOIN applied05 z ON z.req=o.request
        LEFT JOIN evt_seen ev ON ev.owner='' AND ev.event_id=i.event
        WHERE i.peer=? AND i.actor='A' AND i.thread=? ORDER BY i.pos""",(peer,thread)).fetchall()
    # Primary ordering is durable audit sequence, never the time a window was opened.
    # All normal posts have audit receipts. For legacy imports lacking those, use
    # original stored times if available, not a new fabricated send timestamp.
    events=[]
    for row in rows:
        events.append((row['received'],row['arrived'],'in',row))
        if row['response'] is not None:
            events.append((row['committed'],row['issued'],'reply',row))
    for row in _post_rows(db,peer,thread):
        events.append((row['seq'],row['wall'],'sent',row))
    if any(e[0] is None for e in events):
        events.sort(key=lambda e:(e[1] if e[1] is not None else float('inf'),e[0] or 0))
    else:
        events.sort(key=lambda e:e[0])

    valid={}
    shown=[]
    candidates=[]
    invalid_title=False
    enabled=bool(db.execute("""SELECT 1 FROM host_actor,life,desk_peer p
        WHERE actor='A' AND granted=1 AND json_extract(settings,'$.chat')=1
          AND p.id=? AND p.live=1""",(peer,)).fetchone())

    def source_ok(ref):
        kind,key,item_id,sig=ref
        if kind=='dialogue':
            return item_id=='@title' or (key==thread and item_id in valid and valid[item_id]==sig)
        if kind=='chat':
            return key in valid and not key.startswith('reply-')
        if kind=='previous':
            link=db.execute("SELECT * FROM links04 WHERE op=? AND peer=?",(key,peer)).fetchone()
            return bool(link and link['delivery'] in valid and 'reply-'+link['earlier'] in valid
                        and mail._raw_link_valid(db,link))
        return False

    for _,stamp,kind,row in events:
        if kind=='in':
            mid=row['delivery']
            item=_entry(mid,'me',row['body'],stamp)
            ok=bool(enabled and row['allowed'] and mail.valid_text(row['body'])
                    and row['source_hash']==digest(['A',row['body']]))
            seen=True
        elif kind=='reply':
            target=row['delivery']
            mid='reply-'+target
            item=_entry(mid,'them',row['response'],stamp,target=target)
            ok=bool(row['accepted'] and row['answer_hash']==digest(row['response']) and
                    target in valid and mail.free(row['response']) and row['refs'] is not None)
            if ok:
                basis=json.loads(row['refs'])
                ok=all(source_ok(ref) for ref in basis if ref[0]=='dialogue')
                link=db.execute("SELECT * FROM links04 WHERE op=?",(row['op'],)).fetchone()
                if link:
                    ok=bool(ok and link['delivery']==target and link['peer']==peer
                            and 'reply-'+link['earlier'] in valid and mail._raw_link_valid(db,link))
            seen=row['seen'] is not None
            if not seen and row['allowed'] and enabled:
                candidates.append((kind,target,ok))
        else:
            mid=row['id']
            target=row['reply_to']
            item=_entry(mid,'them',row['body'],stamp,target=target)
            ok=bool(enabled and row['allowed'] and mail.free(row['body'])
                    and (not target or target in valid)
                    and row['proof']==_proof(peer,thread,mid,row['op'],row['request'],
                                           target,row['body'],row['basis'],row['created'])
                    and all(source_ok(ref) for ref in json.loads(row['basis'])))
            seen=row['seen'] is not None
            if not seen and row['allowed'] and enabled:
                candidates.append((kind,mid,ok))
        if ok:
            valid[mid]=_signature(peer,thread,item)
        else:
            invalid_title=True
        if (for_user and seen) or (not for_user and ok):
            shown.append(item)
    return shown,valid,candidates,invalid_title


def _directory(db,peer):
    if not mail._enabled(db):
        return [(mail.DEFAULT_THREAD,'三月')]
    return db.execute("""SELECT id,coalesce(title,'新对话') FROM desk_thread
        WHERE actor='A' AND peer=? ORDER BY touched DESC,rowid DESC""",(peer,)).fetchall()


def _actor_view(db,peer,thread):
    rows,refs,_,redact=_messages(db,peer,thread)
    title='三月'
    if mail._enabled(db):
        raw=db.execute("SELECT title FROM desk_thread WHERE peer=? AND actor='A' AND id=?",
                       (peer,thread)).fetchone()
        if not raw:
            raise Denied('对话不可用')
        title=_sendable_title(raw[0] or '新对话')
    # An automatic title may contain the beginning of a revoked message.
    if redact:
        title='对话'
    version=db.execute("SELECT coalesce(max(seq),0) FROM audit05 WHERE kind='thread_renamed' AND ref=?",
                       (thread,)).fetchone()[0]
    refs['@title']=digest([peer,thread,title,version])
    return rows,refs,title


def actor_threads(db,t):
    peer,bound=_scope(db,t)
    items=[]
    for thread,_ in _directory(db,peer):
        if bound is not None and bound!=thread:
            continue
        rows,_,title=_actor_view(db,peer,thread)
        items.append(dict(id=thread,title=title,count=len(rows)))
    return items


def actor_messages(db,t,thread):
    peer=_scope_thread(db,t,thread)
    return _actor_view(db,peer,thread)[0]


def refs_for(db,t,thread,ids):
    """Bind all issued rows in a page to one read transaction and one conversation."""
    peer=_scope_thread(db,t,thread)
    references=_actor_view(db,peer,thread)[1]
    result=[]
    for mid in ids:
        if not isinstance(mid,str) or mid not in references:
            raise Denied('对话记录不可用')
        result.append(['dialogue',thread,mid,references[mid]])
    return result


def ref(db,t,thread,id):
    return refs_for(db,t,thread,[id])[0]


def valid_refs(db,actor,entries):
    """Recheck an entire batch. All conversations must still belong to one visitor."""
    try:
        _check(db,actor)
        grouped={}
        for kind,thread,mid,token in entries:
            if kind!='dialogue' or not all(isinstance(x,str) for x in (thread,mid,token)):
                return False
            grouped.setdefault(thread,[]).append((mid,token))
        for peer, in db.execute('SELECT id FROM desk_peer WHERE live=1'):
            for thread,claims in grouped.items():
                try:
                    mail._require_thread(db,peer,thread)
                except Denied:
                    break
                refs=_actor_view(db,peer,thread)[1]
                if not all(refs.get(mid)==token for mid,token in claims):
                    break
            else:
                return True
        return False
    except (Denied,TypeError,ValueError):
        return False


def valid_ref(db,actor,thread,id,token):
    return valid_refs(db,actor,[('dialogue',thread,id,token)])


def send(db,t,*,thread,body,title=None,reply_to=None):
    """Commit one new outbound item under the native action savepoint."""
    import dialogue
    from authority import audit
    if not db.in_transaction or not mail.free(body):
        raise Denied('消息无法提交')
    peer,bound=_scope(db,t)
    fresh=thread is None
    if fresh:
        if bound is not None or reply_to is not None:
            raise Denied('请从独立机会新建对话')
        heading=mail._title(title) if title is not None else ' '.join(body.split())[:20].strip()
        if not letterguard.sendable(heading):
            raise Denied('对话名称不可用')
    else:
        if title is not None or _scope_thread(db,t,thread)!=peer:
            raise Denied('对话不匹配')
    if reply_to is not None:
        if (not isinstance(reply_to,str) or mail.thread_for(db,reply_to)!=(peer,thread)
            or not db.execute("""SELECT 1 FROM desk_in i JOIN host_turn t
                ON t.op=i.ack AND t.actor=i.actor AND t.phase='applied'
                WHERE i.actor='A' AND i.delivery=? AND i.allowed=1""",(reply_to,)).fetchone()):
            raise Denied('请核对已签收的原信')
    req=db.execute("""SELECT r.request_id FROM model_request r JOIN calls05 x
        ON x.turn=r.turn AND x.req=r.request_id AND x.provider='GPT'
        WHERE r.turn=? AND r.state='unknown' AND x.actor='A' AND x.stage='answered'
        AND x.hold=0""",(t['op'],)).fetchall()
    if len(req)!=1 or db.execute('SELECT 1 FROM desk_out WHERE op=?',(t['op'],)).fetchone():
        raise Denied('当前轮次不可发送')
    request=req[0][0]
    refs=dialogue.authorize_send(db,t,thread,reply_to)
    if not isinstance(refs,(list,tuple)) or any(
            len(z)!=4 or z[0] not in ('chat','previous','dialogue') for z in refs):
        raise Denied('来源不符')
    basis=canonical([z for z in refs if not (z[0]=='dialogue' and z[2]=='@title')])
    with write(db):
        _create(db)
        if db.execute('SELECT 1 FROM dialogue_out WHERE op=? OR request=?',(t['op'],request)).fetchone():
            raise Denied('本轮已经发送')
        if fresh:
            thread=uuid.uuid4().hex
            db.execute("INSERT INTO desk_thread VALUES(?,'A',?,?,0)",(peer,thread,heading))
        mid=uuid.uuid4().hex
        proof=_proof(peer,thread,mid,t['op'],request,reply_to,body,basis,int(fresh))
        db.execute("""INSERT INTO dialogue_out
            (id,peer,actor,thread,op,request,reply_to,body,basis,proof,created,allowed,seen)
            VALUES(?,?,'A',?,?,?,?,?,?,?, ?,1,NULL)""",
            (mid,peer,thread,t['op'],request,reply_to,body,basis,proof,int(fresh)))
        mail._touch(db,peer,thread,' '.join(body.split())[:20].strip())
        audit(db,'dialogue_sent','A',mid,dict(thread=thread,opened=fresh))
    return dict(thread=thread,id=mid)


def _pending_threads(db,peer):
    rows={row[0] for row in db.execute(f"""SELECT DISTINCT i.thread FROM {mail._mail(db)} i
        JOIN desk_out o ON o.delivery=i.delivery AND i.ack=o.op AND o.peer=i.peer
        WHERE i.actor='A' AND i.peer=? AND i.allowed=1 AND o.seen IS NULL""",(peer,))}
    if _exists(db):
        rows.update(row[0] for row in db.execute("""SELECT DISTINCT thread FROM dialogue_out
            WHERE actor='A' AND peer=? AND seen IS NULL AND allowed=1""",(peer,)))
    return rows


def mailbox_stats(db,peer,items):
    """Only check full provenance for threads with a pending display."""
    waiting=_pending_threads(db,peer)
    if _exists(db):
        for k,n in db.execute("""SELECT s.thread,count(*) FROM dialogue_out s
            JOIN host_turn t ON t.op=s.op AND t.phase='applied'
            WHERE s.actor='A' AND s.peer=? AND s.seen IS NOT NULL GROUP BY s.thread""",(peer,)):
            items[k]['count']+=n
        # Do not use a new conversation's title to bypass the original grant.
        for k,mid in db.execute("""SELECT thread,id FROM dialogue_out
              WHERE peer=? AND actor='A' AND created=1 AND seen IS NULL""",(peer,)):
            if k not in waiting:
                items[k]['title']='对话'
            else:
                items[k]['_pending_title']=mid
    for k in waiting:
        _,_,pending,_=_messages(db,peer,k,for_user=True)
        item=items[k]
        item['unread']=sum(1 for _,_,ok in pending if ok)
        ready={mid for kind,mid,ok in pending if kind=='sent' and ok}
        item['count']+=len(ready)
        if item.pop('_pending_title',None) not in ready | {None}:
            item['title']='对话'


def _visitor_rows(db,peer,thread):
    """Already-displayed items use their original receipt. Never expose a pending body."""
    events=[]
    answered=set()
    for item in mail._thread(db,'A',peer,True,thread,internal=True):
        mid=item['_key']
        events.append((item['_received'],item['at'],
                       _entry(mid,'me',item['text'],item['at'],item['progress'])))
        if item['reply'] is not None:
            events.append((item['_committed'],item['_issued'],
                           _entry('reply-'+mid,'them',item['reply'],item['_issued'],target=mid)))
    for r in _post_rows(db,peer,thread,seen_only=True):
        if r['reply_to'] is not None:
            answered.add(r['reply_to'])
        events.append((r['seq'],r['wall'],
                       _entry(r['id'],'them',r['body'],r['wall'],target=r['reply_to'])))
    if any(e[0] is None for e in events):
        events.sort(key=lambda e:(e[1] if e[1] is not None else float('inf'),e[0] or 0))
    else:
        events.sort(key=lambda e:e[0])
    rows=[r[2] for r in events]
    for msg in rows:
        if msg['side']=='me' and msg['id'] in answered:
            msg['progress']='已签收'
    return rows


def timeline(d,a,*,thread=mail.DEFAULT_THREAD):
    """Single-thread GUI entry. Only the currently visible conversation may mark seen."""
    from archive05 import mutable
    mutable(d)
    if a!='A':
        raise Denied()
    with closing(open_existing(d/'working.db',readonly=True)) as db:
        db.execute('BEGIN')
        peer=mail.visitor(db,d)
        mail._require_thread(db,peer,thread)
        if thread not in _pending_threads(db,peer) or not _messages(db,peer,thread,for_user=True)[2]:
            return _visitor_rows(db,peer,thread)
    from archive05 import mutable,invalidate
    mutable(d)
    with closing(open_existing(d/'working.db')) as db,write(db):
        if mail.visitor(db,d)!=peer:
            raise Denied()
        mail._require_thread(db,peer,thread)
        before=db.total_changes
        now=int(time.time())
        for kind,target,ok in _messages(db,peer,thread,for_user=True)[2]:
            if kind=='sent':
                if ok:
                    db.execute('UPDATE dialogue_out SET seen=? WHERE id=? AND seen IS NULL',(now,target))
                else:
                    db.execute('UPDATE dialogue_out SET allowed=0 WHERE id=? AND seen IS NULL',(target,))
            elif ok:
                db.execute("UPDATE desk_out SET seen=? WHERE delivery=? AND seen IS NULL",(now,target))
            else:
                db.execute("UPDATE desk_in SET allowed=0 WHERE delivery=? AND peer=? AND allowed<>0",(target,peer))
        result=_visitor_rows(db,peer,thread)
        if before!=db.total_changes:
            invalidate(d)
        return result
