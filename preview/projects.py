"""Resolve project membership only for project statistics. Never open workspace paths."""
import json
import ntpath
import posixpath
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing

from preview.history import digest, retention_start
from preview.remote_live import catalog, local_file


def directory(cwd):
    """Compare Windows paths consistently, including on a non-Windows monitor."""
    if not isinstance(cwd,str) or not cwd.strip():
        return None,None
    if cwd.startswith("/"):
        path = posixpath.normpath(cwd)
        return path,posixpath.basename(path)
    if not ntpath.isabs(cwd):
        return None,None
    path = ntpath.normpath(cwd)
    if path.startswith("\\\\?\\UNC\\"):
        path = "\\\\"+path[8:]
    path = path.removeprefix("\\\\?\\")
    return ntpath.normcase(path),ntpath.basename(path)


def settings(home):
    path = home/".codex-global-state.sqlite"
    if not path.is_file() or not local_file(path):
        return {},False
    prefs = {}
    partial = False
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.3)) as db:
        rows = db.execute("""SELECT key,value FROM settings WHERE scope='global' AND key IN
            ('local-projects','thread-project-assignments','projectless-thread-ids',
             'app-server-project-id-by-legacy-project-id-by-host')""")
        # Each setting is independent. A broken alias must not undo an
        # explicit decision to leave another thread unassigned.
        for key,raw in rows:
            try:
                value = json.loads(raw)
            except (ValueError,TypeError,RecursionError):
                partial = True
                continue
            if key=="projectless-thread-ids" and isinstance(value,list):
                clean = [item for item in value if isinstance(item,str)]
            elif key!="projectless-thread-ids" and isinstance(value,dict):
                clean = {k:v for k,v in value.items() if isinstance(v,dict)}
            else:
                partial = True
                continue
            partial |= len(clean)!=len(value)
            prefs[key] = clean
    return prefs,partial


def project_index(db, prefs):
    """Desktop assignments and the thread index can refer to different IDs."""
    names = {}
    roots = defaultdict(set)
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "projects" in tables:
        names.update(db.execute("SELECT id,name FROM projects"))
        if "project_roots" in tables:
            for key,path in db.execute("SELECT project_id,path FROM project_roots"):
                if key in names:
                    roots[directory(path)[0]].add(key)
    aliases = {}
    for mapping in prefs.get("app-server-project-id-by-legacy-project-id-by-host",{}).values():
        aliases.update((old,new) for old,new in mapping.items() if isinstance(new,str) and new in names)
    for key,item in prefs.get("local-projects",{}).items():
        key = aliases.get(key,key)
        names[key] = item.get("name")
        paths = item.get("rootPaths")
        if isinstance(paths,list):
            for path in paths:
                roots[directory(path)[0]].add(key)
    return names,roots,aliases


def local_projects(home, since, prefs, projects):
    path = home/"state_5.sqlite"
    if not path.is_file() or not local_file(path):
        return
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.3)) as db:
        names,roots,aliases = project_index(db,prefs)
        assignments = prefs.get("thread-project-assignments",{})
        unassigned = set(prefs.get("projectless-thread-ids",[]))
        columns = {r[1] for r in db.execute("PRAGMA table_info(threads)")}
        cwd = "cwd" if "cwd" in columns else "NULL"
        project = "project_id" if "project_id" in columns else "NULL"
        def resolve(raw,key):
            folder,short = directory(raw)
            if not key and folder and len(roots.get(folder,()))==1:
                key, = roots[folder]
            name = names.get(key)
            if isinstance(name,str) and ntpath.isabs(name):
                name = directory(name)[1]
            if isinstance(name,str) and name.strip():
                return digest("project\0"+str(key))[:16],name
            if short:
                return digest("folder\0"+folder)[:16],short

        # Archived threads can still have batches. Resolve repeated paths once
        # per read, after applying explicit assignments to shared directories.
        resolved = {}
        rows = db.execute(f"SELECT id,{cwd},{project} FROM threads WHERE updated_at>=?",(since,))
        for thread,raw,key in rows:
            if thread in unassigned or not isinstance(thread,str):
                continue
            assigned = assignments.get(thread)
            if assigned and assigned.get("projectKind")=="local":
                legacy = assigned.get("projectId")
                if isinstance(legacy,str):
                    key = aliases.get(legacy,legacy)
            pair = raw,key
            if pair not in resolved:
                resolved[pair] = resolve(raw,key)
            if resolved[pair]:
                projects[digest(thread)[:16]] = resolved[pair]


def paired_projects(home, now, devices, projects):
    path = home/"sqlite/codex.db"
    if not devices or not path.is_file() or not local_file(path):
        return
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.3)) as db:
        if not any(r[1]=="cwd" for r in db.execute("PRAGMA table_info(local_thread_catalog)")):
            return
        entries = catalog(db,set(),now)
        for host,thread,cwd in db.execute("SELECT host_id,thread_id,cwd FROM local_thread_catalog"):
            if thread not in entries or entries[thread][0]!=host:
                continue
            session = digest(thread)[:16]
            device = "远程 "+digest(host)[:4].upper()
            folder,short = directory(cwd)
            if short and devices.get(session)==device:
                projects[session] = (digest(host+"\0"+folder)[:16],device+" · "+short)


def prepare_projects(db, home, start, end, now, previous=None):
    projects = {}
    devices = dict(db.execute("""SELECT session,device FROM paired_batches
        WHERE at>=? AND at<? GROUP BY session""",(start,end)))
    try:
        prefs,partial = settings(home)
    except (OSError,sqlite3.Error,ValueError,TypeError):
        prefs = {}
        partial = True
    try:
        local_projects(home,retention_start(now),prefs,projects)
    except (OSError,sqlite3.Error,TypeError,AttributeError):
        # A damaged or locked catalog must not hide measured batches.
        partial = True
    try:
        paired_projects(home,now,devices,projects)
    except (OSError,sqlite3.Error,TypeError,AttributeError):
        partial = True
    # Both keys have fixed width. Compare only assignments, never paths or
    # labels. A rename needs fresh labels but no recalculation of usage.
    membership = digest("".join(session+key for session,(key,_) in projects.items()))
    if previous!=membership:
        db.execute("""CREATE TEMP TABLE IF NOT EXISTS session_projects(
            session TEXT PRIMARY KEY,project TEXT NOT NULL) WITHOUT ROWID""")
        db.execute("DELETE FROM session_projects")
        db.executemany("INSERT INTO session_projects VALUES(?,?)",
                       ((session,key) for session,(key,_) in projects.items()))
    names = dict(projects.values())
    names["unknown"] = "未识别项目"
    counts = Counter(name.casefold() for name in names.values())
    for key,name in names.items():
        if key!="unknown" and counts[name.casefold()]>1:
            names[key] += " · "+key[:6]
    return names,partial,membership
