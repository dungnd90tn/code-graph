"""Normalized SQLite storage, FTS ranking, and bounded traversal."""
from collections import defaultdict
import json
import re
import sqlite3
import zlib

SCHEMA = 2


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def vocabulary(text):
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    text = re.sub(r"([A-Z])([A-Z][a-z])", r"\1 \2", text)
    return " ".join(re.findall(r"[^\W_]+", text, re.UNICODE))


def create(path, nodes, edges, manifest, extractions=None):
    db = sqlite3.connect(path)
    try:
        db.executescript('''
            PRAGMA foreign_keys=ON;
            CREATE TABLE manifest(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE files(id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, corpus TEXT NOT NULL);
            CREATE TABLE nodes(id TEXT PRIMARY KEY, file_id INTEGER REFERENCES files(id),
                label TEXT NOT NULL, kind TEXT NOT NULL, line INTEGER, end_line INTEGER,
                qualified TEXT, signature TEXT, summary TEXT, metadata TEXT NOT NULL);
            CREATE TABLE edges(id INTEGER PRIMARY KEY, source TEXT NOT NULL REFERENCES nodes(id),
                target TEXT NOT NULL REFERENCES nodes(id), relation TEXT NOT NULL,
                file_id INTEGER REFERENCES files(id), line INTEGER, column_number INTEGER, resolution TEXT, candidates TEXT);
            CREATE INDEX edges_source ON edges(source);
            CREATE INDEX edges_target ON edges(target);
            CREATE INDEX nodes_file ON nodes(file_id);
            CREATE INDEX nodes_label ON nodes(label);
            CREATE INDEX nodes_qualified ON nodes(qualified);
            CREATE TABLE extraction_cache(path TEXT PRIMARY KEY, sha256 TEXT NOT NULL,
                engine TEXT NOT NULL, payload BLOB NOT NULL);
            CREATE VIRTUAL TABLE symbols USING fts5(label, path, vocabulary, tokenize='unicode61 remove_diacritics 2');
        ''')
        db.execute(f"PRAGMA user_version={SCHEMA}")
        files = {}
        for node in nodes:
            path_name = node.get("file")
            if path_name and path_name not in files:
                cur = db.execute("INSERT INTO files(path,corpus) VALUES (?,?)", (path_name, node["corpus"]))
                files[path_name] = cur.lastrowid
            row = db.execute("INSERT INTO nodes VALUES (?,?,?,?,?,?,?,?,?,?)", (
                node["id"], files.get(path_name), node["label"], node["kind"], node.get("line"),
                node.get("end_line"), node.get("qualified", ""), node.get("signature", ""),
                node.get("summary", ""), compact(node.get("metadata", {}))))
            words = vocabulary(" ".join([node["label"], node.get("qualified", ""), node.get("summary", ""),
                                          node.get("vocabulary", "")]))
            db.execute("INSERT INTO symbols(rowid,label,path,vocabulary) VALUES (?,?,?,?)",
                       (row.lastrowid, node["label"], path_name or "", words))
        for edge in edges:
            db.execute("INSERT INTO edges(source,target,relation,file_id,line,column_number,resolution,candidates) VALUES (?,?,?,?,?,?,?,?)", (
                edge["source"], edge["target"], edge["relation"], files.get(edge.get("file")), edge.get("line"),
                edge.get("column"),
                edge.get("resolution", "syntax"), compact(edge.get("candidates", []))))
        db.executemany("INSERT INTO manifest VALUES (?,?)", [(k, compact(v)) for k, v in manifest.items()])
        db.executemany("INSERT INTO extraction_cache VALUES (?,?,?,?)", [
            (file, record['sha256'], record['engine'], zlib.compress(compact(record['fragment']).encode('utf-8')))
            for file, record in (extractions or {}).items()
        ])
        db.execute("INSERT INTO symbols(symbols) VALUES ('optimize')")
        db.commit()
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("SQLite integrity check failed")
    finally:
        db.close()


class Graph:
    def __init__(self, path):
        self.db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            self.db.row_factory = sqlite3.Row
            self.version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if self.version not in {1, SCHEMA}:
                raise ValueError("Unsupported cache schema; rebuild the graph")
            self.manifest = {r[0]: json.loads(r[1]) for r in self.db.execute("SELECT key,value FROM manifest")}
            if not {'files', 'coverage', 'engine_sha256', 'built_at'} <= self.manifest.keys():
                raise ValueError('Incomplete graph manifest; rebuild the graph')
            if self.version >= 2:
                self.db.execute('SELECT path FROM extraction_cache LIMIT 0')
        except BaseException:
            self.close()
            raise

    def extraction(self, file, sha256, engine):
        if self.version < 2:
            return None
        row = self.db.execute('SELECT payload FROM extraction_cache WHERE path=? AND sha256=? AND engine=?',
                              (file, sha256, engine)).fetchone()
        return json.loads(zlib.decompress(row[0])) if row else None

    def close(self):
        self.db.close()

    def node(self, node_id):
        row = self.db.execute('''SELECT n.*, f.path AS file, f.corpus FROM nodes n
                                LEFT JOIN files f ON f.id=n.file_id WHERE n.id=?''', (node_id,)).fetchone()
        if row is None:
            raise ValueError(f"Unknown node: {node_id}")
        result = {k: row[k] for k in row.keys() if k != "file_id" and row[k] not in (None, "")}
        metadata = json.loads(result.pop("metadata"))
        if metadata:
            result["metadata"] = metadata
        return result

    def search(self, text, corpus="all", path_prefix="", kind=None, limit=40):
        terms = list(dict.fromkeys(vocabulary(text).split()))[:24]
        filters, params = [], []
        if kind is None:
            filters.append("(n.kind!='external' OR n.id=?)")
            params.append(text)
        if corpus != "all":
            filters.append("f.corpus=?"); params.append(corpus)
        if path_prefix:
            filters.append("(f.path=? OR substr(f.path,1,?)=?)")
            params.extend([path_prefix.rstrip("/"), len(path_prefix.rstrip("/")) + 1, path_prefix.rstrip("/") + "/"])
        if kind:
            filters.append("n.kind=?"); params.append(kind)
        where = " AND ".join(filters) or "1"
        exact = self.db.execute(f'''SELECT n.id FROM nodes n LEFT JOIN files f ON f.id=n.file_id
                 WHERE {where} AND (n.id=? OR lower(n.label)=lower(?) OR lower(n.qualified)=lower(?))
                 ORDER BY n.id LIMIT ?''', (*params, text, text, text, limit)).fetchall()
        ranked = [r[0] for r in exact]
        if terms:
            expression = " OR ".join('"' + word.replace('"', '""') + '"*' for word in terms)
            rows = self.db.execute(f'''SELECT n.id, bm25(symbols,8,2,3) AS rank FROM symbols
                JOIN nodes n ON n.rowid=symbols.rowid LEFT JOIN files f ON f.id=n.file_id
                WHERE symbols MATCH ? AND {where} ORDER BY rank,n.id LIMIT ?''',
                (expression, *params, limit)).fetchall()
            ranked.extend(r[0] for r in rows if r[0] not in ranked)
        return ranked[:limit]

    def edges(self, node_ids, direction="both", relations=None, limit=6000):
        if not node_ids:
            return []
        ids = sorted(set(node_ids))
        result, seen = [], set()
        for start in range(0, len(ids), 200):
            batch = ids[start:start + 200]
            marks = ",".join("?" for _ in batch)
            clause = f"e.source IN ({marks})"
            params = list(batch)
            if direction == "incoming":
                clause = f"e.target IN ({marks})"
            elif direction == "both":
                clause = f"({clause} OR e.target IN ({marks}))"; params.extend(batch)
            if relations:
                clause += " AND e.relation IN (" + ",".join("?" for _ in relations) + ")"; params.extend(relations)
            rows = self.db.execute(f'''SELECT e.*,f.path AS file FROM edges e LEFT JOIN files f ON f.id=e.file_id
                                      WHERE {clause} ORDER BY e.id LIMIT ?''', (*params, limit + 1))
            for row in rows:
                if row["id"] in seen:
                    continue
                seen.add(row["id"])
                item = {k: row[k] for k in row.keys() if k not in {"id", "file_id"} and row[k] is not None}
                candidates = json.loads(item.pop("candidates"))
                if candidates:
                    item["candidates"] = candidates
                result.append(item)
                if len(result) > limit:
                    return result
        return result

    def walk(self, seeds, depth=1, direction="both", relations=None, cap=2000):
        scores = {node_id: 1 / (1 + i * .08) for i, node_id in enumerate(seeds)}
        distances = dict.fromkeys(seeds, 0)
        frontier, evidence, cut = set(seeds), [], False
        for hop in range(1, depth + 1):
            edges = self.edges(frontier, direction, relations)
            if len(edges) > 6000:
                edges = edges[:6000]; cut = True
            following = set()
            for edge in edges:
                a, b = edge["source"], edge["target"]
                factor = .2 if edge["relation"] == "contains" else .65
                for source, target in ((a, b), (b, a)) if direction == "both" else (((b, a),) if direction == "incoming" else ((a, b),)):
                    if source not in frontier or target in distances:
                        continue
                    if len(distances) + len(following) >= cap and target not in following:
                        cut = True; continue
                    following.add(target)
                    scores[target] = max(scores.get(target, 0), scores[source] * factor)
            evidence.extend(edges)
            distances.update(dict.fromkeys(following, hop))
            frontier = following
            if not frontier:
                break
        ranked = sorted(distances, key=lambda n: (distances[n] != 0, -scores[n], n))
        return ranked, distances, cut

    def route(self, source, target, directed=False, cap=10000, relations=None):
        previous, frontier = {source: None}, {source}
        while frontier and target not in previous:
            following = set()
            evidence = self.edges(frontier, "outgoing" if directed else "both", relations)
            if len(evidence) > 6000:
                return [], [], True
            for edge in evidence:
                pairs = [(edge["source"], edge["target"])]
                if not directed:
                    pairs.append((edge["target"], edge["source"]))
                for a, b in pairs:
                    if a not in frontier or b in previous:
                        continue
                    if len(previous) >= cap:
                        return [], [], True
                    previous[b] = (a, edge)
                    if b == target:
                        break
                    if edge["resolution"] not in {"ambiguous", "external_or_unresolved"} or b == edge["source"]:
                        following.add(b)
                if target in previous:
                    break
            frontier = following
        if target not in previous:
            return [], [], False
        route, edges = [target], []
        while previous[route[-1]] is not None:
            parent, edge = previous[route[-1]]
            route.append(parent)
            edges.append(edge)
        return route[::-1], edges[::-1], False

    def overview(self):
        files = self.db.execute("SELECT corpus,count(*) AS files FROM files GROUP BY corpus").fetchall()
        kinds = self.db.execute("SELECT kind,count(*) AS count FROM nodes GROUP BY kind ORDER BY count DESC").fetchall()
        return {"corpora": [dict(r) for r in files], "kinds": [dict(r) for r in kinds],
                "nodes": self.db.execute("SELECT count(*) FROM nodes").fetchone()[0],
                "edges": self.db.execute("SELECT count(*) FROM edges").fetchone()[0]}
