-- CreatorFlow · 消息信息图谱
-- 唯一建库来源；执行：python scripts/init_db.py
-- 口径：所有 CHECK 白名单与 core/enums.py 逐字一致（tests/test_storage.py 交叉核对）。
-- 时间一律 ISO-8601 UTC 文本；ID 一律 `前缀_16位hex`。

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
-- 注意：user_version 必须写在文件末尾（见最后一行）。
-- 它写在这里的话，只要下面的建表中途失败，库里就留下"版本是 1、表却缺一半"的假象，
-- 之后 init_db 一看版本够就永远早退，坏库再也修不回来。

-- ① 导入的消息 --------------------------------------------------------------
CREATE TABLE IF NOT EXISTS message (
  id          TEXT PRIMARY KEY,
  title       TEXT NOT NULL DEFAULT '',
  channel     TEXT NOT NULL DEFAULT 'paste'
              CHECK (channel IN ('paste', 'file', 'batch', 'demo', 'manual')),
  sender      TEXT NOT NULL DEFAULT '',
  sent_at     TEXT,
  raw_text    TEXT NOT NULL CHECK (length(trim(raw_text)) > 0),
  note        TEXT NOT NULL DEFAULT '',
  status      TEXT NOT NULL DEFAULT 'imported'
              CHECK (status IN ('imported', 'extracted', 'reviewed')),
  created_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_message_created ON message(created_at DESC);

-- ② 每次模型调用的留痕（成功与失败都记）---------------------------------------
CREATE TABLE IF NOT EXISTS extraction (
  id             TEXT PRIMARY KEY,
  message_id     TEXT NOT NULL REFERENCES message(id) ON DELETE CASCADE,
  model_name     TEXT NOT NULL DEFAULT '',
  llm_mode       TEXT NOT NULL DEFAULT 'mock'
                 CHECK (llm_mode IN ('live', 'mock', 'replay')),
  prompt_version TEXT NOT NULL DEFAULT '',
  entity_count   INTEGER NOT NULL DEFAULT 0 CHECK (entity_count >= 0),
  relation_count INTEGER NOT NULL DEFAULT 0 CHECK (relation_count >= 0),
  status         TEXT NOT NULL DEFAULT 'ok' CHECK (status IN ('ok', 'failed')),
  error          TEXT NOT NULL DEFAULT '',
  summary        TEXT NOT NULL DEFAULT '',
  attempts       INTEGER NOT NULL DEFAULT 1 CHECK (attempts BETWEEN 1 AND 5),
  latency_ms     INTEGER NOT NULL DEFAULT 0 CHECK (latency_ms >= 0),
  created_at     TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_extraction_message ON extraction(message_id, created_at DESC);

-- ③ 候选实体（模型给的，等人拍板）---------------------------------------------
CREATE TABLE IF NOT EXISTS candidate_entity (
  id            TEXT PRIMARY KEY,
  extraction_id TEXT NOT NULL REFERENCES extraction(id) ON DELETE CASCADE,
  message_id    TEXT NOT NULL REFERENCES message(id) ON DELETE CASCADE,
  seq           INTEGER NOT NULL DEFAULT 1 CHECK (seq >= 1),
  name          TEXT NOT NULL CHECK (length(trim(name)) > 0),
  etype         TEXT NOT NULL DEFAULT 'other'
                CHECK (etype IN ('person', 'organization', 'place', 'event',
                                 'concept', 'object', 'time', 'quantity', 'other')),
  aliases       TEXT NOT NULL DEFAULT '[]',
  description   TEXT NOT NULL DEFAULT '',
  evidence      TEXT NOT NULL DEFAULT '',
  confidence    REAL NOT NULL DEFAULT 0.5 CHECK (confidence >= 0 AND confidence <= 1),
  review_status TEXT NOT NULL DEFAULT 'needs_review'
                CHECK (review_status IN ('needs_review', 'approved', 'rejected')),
  reviewer_note TEXT NOT NULL DEFAULT '',
  edited        INTEGER NOT NULL DEFAULT 0 CHECK (edited IN (0, 1)),
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_entity_message ON candidate_entity(message_id, seq);
CREATE INDEX IF NOT EXISTS idx_entity_status ON candidate_entity(review_status);

-- ④ 候选关系（两端指向候选实体，人改名也不会断链）-----------------------------
CREATE TABLE IF NOT EXISTS candidate_relation (
  id            TEXT PRIMARY KEY,
  extraction_id TEXT NOT NULL REFERENCES extraction(id) ON DELETE CASCADE,
  message_id    TEXT NOT NULL REFERENCES message(id) ON DELETE CASCADE,
  seq           INTEGER NOT NULL DEFAULT 1 CHECK (seq >= 1),
  from_id       TEXT NOT NULL REFERENCES candidate_entity(id) ON DELETE CASCADE,
  to_id         TEXT NOT NULL REFERENCES candidate_entity(id) ON DELETE CASCADE,
  rtype         TEXT NOT NULL DEFAULT 'related'
                CHECK (rtype IN ('part_of', 'participates', 'located_in', 'owns',
                                 'influences', 'causes', 'related', 'opposes')),
  description   TEXT NOT NULL DEFAULT '',
  evidence      TEXT NOT NULL DEFAULT '',
  confidence    REAL NOT NULL DEFAULT 0.5 CHECK (confidence >= 0 AND confidence <= 1),
  review_status TEXT NOT NULL DEFAULT 'needs_review'
                CHECK (review_status IN ('needs_review', 'approved', 'rejected')),
  reviewer_note TEXT NOT NULL DEFAULT '',
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL,
  CHECK (from_id <> to_id)
);

CREATE INDEX IF NOT EXISTS idx_relation_message ON candidate_relation(message_id, seq);

-- ⑤ 程序发现的校验问题（引文不在原文之类）-------------------------------------
CREATE TABLE IF NOT EXISTS validation_issue (
  id          TEXT PRIMARY KEY,
  message_id  TEXT NOT NULL REFERENCES message(id) ON DELETE CASCADE,
  code        TEXT NOT NULL
              CHECK (code IN ('quote_not_found', 'relation_endpoint_missing',
                              'duplicate_entity_merged', 'model_emitted_review_status',
                              'empty_model_field')),
  detail      TEXT NOT NULL DEFAULT '',
  source_ref  TEXT NOT NULL DEFAULT '',
  created_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_issue_message ON validation_issue(message_id);

-- ⑥ 信息图谱：人确认之后才进得来 -----------------------------------------------
CREATE TABLE IF NOT EXISTS graph_node (
  id            TEXT PRIMARY KEY,
  key           TEXT NOT NULL UNIQUE CHECK (length(trim(key)) > 0),
  name          TEXT NOT NULL CHECK (length(trim(name)) > 0),
  etype         TEXT NOT NULL DEFAULT 'other'
                CHECK (etype IN ('person', 'organization', 'place', 'event',
                                 'concept', 'object', 'time', 'quantity', 'other')),
  description   TEXT NOT NULL DEFAULT '',
  aliases       TEXT NOT NULL DEFAULT '[]',
  message_ids   TEXT NOT NULL DEFAULT '[]',
  mention_count INTEGER NOT NULL DEFAULT 1 CHECK (mention_count >= 1),
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS graph_edge (
  id          TEXT PRIMARY KEY,
  from_node   TEXT NOT NULL REFERENCES graph_node(id) ON DELETE CASCADE,
  to_node     TEXT NOT NULL REFERENCES graph_node(id) ON DELETE CASCADE,
  rtype       TEXT NOT NULL DEFAULT 'related'
              CHECK (rtype IN ('part_of', 'participates', 'located_in', 'owns',
                               'influences', 'causes', 'related', 'opposes')),
  description TEXT NOT NULL DEFAULT '',
  weight      REAL NOT NULL DEFAULT 0.5 CHECK (weight >= 0 AND weight <= 1),
  support     INTEGER NOT NULL DEFAULT 1 CHECK (support >= 1),
  created_at  TEXT NOT NULL,
  CHECK (from_node <> to_node),
  UNIQUE (from_node, to_node, rtype)
);

CREATE INDEX IF NOT EXISTS idx_edge_from ON graph_edge(from_node);
CREATE INDEX IF NOT EXISTS idx_edge_to ON graph_edge(to_node);

-- ⑦ 事件流（谁在什么时候确认了什么）-------------------------------------------
CREATE TABLE IF NOT EXISTS review_event (
  id            TEXT PRIMARY KEY,
  target_type   TEXT NOT NULL
                CHECK (target_type IN ('message', 'entity', 'relation', 'node', 'edge', 'export')),
  target_id     TEXT NOT NULL,
  action        TEXT NOT NULL
                CHECK (action IN ('imported', 'extracted', 'edited', 'approved',
                                  'rejected', 'merged', 'exported', 'reset')),
  before_status TEXT,
  after_status  TEXT,
  before_text   TEXT,
  after_text    TEXT,
  actor_type    TEXT NOT NULL CHECK (actor_type IN ('ai', 'human', 'system')),
  actor_label   TEXT NOT NULL DEFAULT 'local_user',
  note          TEXT NOT NULL DEFAULT '',
  created_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_event_created ON review_event(created_at DESC);

-- ⑧ 导出记录：每次导出都有指纹 -------------------------------------------------
CREATE TABLE IF NOT EXISTS export_record (
  id            TEXT PRIMARY KEY,
  export_format TEXT NOT NULL
                CHECK (export_format IN ('markdown', 'json', 'csv', 'mermaid', 'html', 'graphml')),
  file_path     TEXT NOT NULL,
  file_sha256   TEXT NOT NULL DEFAULT '',
  node_count    INTEGER NOT NULL DEFAULT 0 CHECK (node_count >= 0),
  edge_count    INTEGER NOT NULL DEFAULT 0 CHECK (edge_count >= 0),
  message_count INTEGER NOT NULL DEFAULT 0 CHECK (message_count >= 0),
  created_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_export_created ON export_record(created_at DESC);

-- ⑩ 节点档案：用户直接改的那部分 ---------------------------------------------
-- 图是从候选算出来的，用户改的东西不能写进 graph_node（下次重建就丢了），
-- 所以覆盖项单独存一份：重建时盖在自动结果上，没填的字段继续跟着模型走。
CREATE TABLE IF NOT EXISTS node_profile (
  node_key    TEXT PRIMARY KEY,
  name        TEXT NOT NULL DEFAULT '',
  etype       TEXT DEFAULT NULL
              CHECK (etype IS NULL OR etype IN ('person', 'organization', 'place',
                                                'event', 'concept', 'object')),
  description TEXT NOT NULL DEFAULT '',
  aliases     TEXT DEFAULT NULL,          -- JSON 数组；NULL = 不覆盖，[] = 明确清空
  extras      TEXT NOT NULL DEFAULT '{}', -- JSON 对象：自定义键值字段
  updated_at  TEXT NOT NULL
);

-- ⑪ 版本快照：整张图的一个副本 -----------------------------------------------
-- 只存 JSON 快照，不存明细行：快照是"回看和还原用"的，不需要参与查询与联表。
CREATE TABLE IF NOT EXISTS graph_version (
  id         TEXT PRIMARY KEY,
  label      TEXT NOT NULL CHECK (length(trim(label)) > 0),
  note       TEXT NOT NULL DEFAULT '',
  node_count INTEGER NOT NULL DEFAULT 0 CHECK (node_count >= 0),
  edge_count INTEGER NOT NULL DEFAULT 0 CHECK (edge_count >= 0),
  payload    TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_version_created ON graph_version(created_at DESC);

-- ⑫ 导入原件：用户上传的文件本身 -------------------------------------------
-- 只记相对路径：数据目录整体搬走时附件跟着走，不用改任何一行记录。
CREATE TABLE IF NOT EXISTS attachment (
  id           TEXT PRIMARY KEY,
  message_id   TEXT NOT NULL REFERENCES message(id) ON DELETE CASCADE,
  filename     TEXT NOT NULL,
  stored_name  TEXT NOT NULL,
  sha256       TEXT NOT NULL,
  size_bytes   INTEGER NOT NULL DEFAULT 0 CHECK (size_bytes >= 0),
  kind         TEXT NOT NULL DEFAULT '',
  created_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_attachment_message ON attachment(message_id);
-- 同一个文件重复导入同一条消息时不该多出一行（按内容寻址，改个文件名也算同一个）。
CREATE UNIQUE INDEX IF NOT EXISTS idx_attachment_unique ON attachment(message_id, sha256);

-- 结构全部就位之后才打版本号：这一步就是"建库成功"的提交点。
PRAGMA user_version = 3;
