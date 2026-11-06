-- CreatorFlow 数据库结构（sqlite3 >= 3.35）
-- 唯一建库来源；执行：python scripts/init_db.py
-- 10 张表：project / source_document / prompt_run / strategy_draft / content_draft
--         claim / claim_source / validation_issue / review_event / export_record
-- 口径与 docs/plan/01-technical-design.md §5.2 逐字一致；改动必须同步
-- core/enums.py 与 tests/test_storage.py。

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA user_version = 6;

-- ── 项目 ────────────────────────────────────────────────────────────────
CREATE TABLE project (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 120),
  project_type TEXT NOT NULL CHECK (project_type IN (
    'intangible_heritage', 'local_tourism', 'cultural_product', 'other')),
  background TEXT NOT NULL DEFAULT '',
  goals TEXT NOT NULL DEFAULT '',
  audiences TEXT NOT NULL DEFAULT '',
  platforms TEXT NOT NULL DEFAULT '',
  tone TEXT NOT NULL DEFAULT '',
  content_constraints TEXT NOT NULL DEFAULT '',   -- 需求里的 constraints，避开 SQL 关键字
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

-- ── 资料来源：source_id 项目内唯一（S1/S2/…）────────────────────────────
CREATE TABLE source_document (
  project_id TEXT NOT NULL REFERENCES project(id) ON DELETE CASCADE,
  source_id TEXT NOT NULL
    CHECK (length(source_id) BETWEEN 1 AND 32 AND source_id GLOB '[A-Za-z0-9_-]*'),
  title TEXT NOT NULL CHECK (length(trim(title)) > 0),
  content TEXT NOT NULL,
  source_type TEXT NOT NULL DEFAULT 'user_provided'
    CHECK (source_type IN ('user_provided', 'image_analysis', 'web_search', 'other')),
  is_demo_data INTEGER NOT NULL DEFAULT 0 CHECK (is_demo_data IN (0, 1)),
  created_at TEXT NOT NULL,
  PRIMARY KEY (project_id, source_id)
);

-- ── 每次模型调用留痕：没有 key 列，response 已脱敏且截断 ─────────────────
CREATE TABLE prompt_run (
  id TEXT PRIMARY KEY,
  project_id TEXT REFERENCES project(id) ON DELETE SET NULL,
  stage TEXT NOT NULL CHECK (stage IN ('strategy', 'content', 'claim_check')),
  prompt_module TEXT NOT NULL,
  prompt_version TEXT NOT NULL,
  prompt_sha256 TEXT NOT NULL DEFAULT '',
  model_name TEXT NOT NULL DEFAULT '',
  llm_mode TEXT NOT NULL CHECK (llm_mode IN ('live', 'mock', 'replay')),
  request_hash TEXT NOT NULL,
  idempotency_key TEXT NOT NULL,
  attempt INTEGER NOT NULL DEFAULT 1 CHECK (attempt BETWEEN 1 AND 5),
  status TEXT NOT NULL DEFAULT 'ok' CHECK (status IN ('ok', 'failed')),
  error_class TEXT,
  latency_ms INTEGER NOT NULL DEFAULT 0,
  input_tokens INTEGER,
  output_tokens INTEGER,
  response_text TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  UNIQUE (idempotency_key, attempt)
);

-- ── 策略草稿：7 个 JSON 字段，版本单调 ─────────────────────────────────
CREATE TABLE strategy_draft (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES project(id) ON DELETE CASCADE,
  version INTEGER NOT NULL CHECK (version >= 1),
  objective TEXT NOT NULL,
  audience_insights TEXT NOT NULL DEFAULT '[]',   -- [{"text","is_assumption"}]
  key_messages TEXT NOT NULL DEFAULT '[]',        -- [{"text","priority"}]
  content_pillars TEXT NOT NULL DEFAULT '[]',     -- [{"name","angle"}]
  channel_plan TEXT NOT NULL DEFAULT '[]',        -- [{"platform","cadence","note"}]
  execution_checklist TEXT NOT NULL DEFAULT '[]', -- [{"step","owner","due_hint"}]
  missing_information TEXT NOT NULL DEFAULT '[]', -- [str]
  prompt_run_id TEXT REFERENCES prompt_run(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL,
  UNIQUE (project_id, version)
);

-- ── 内容草稿：两类内容各自独立编号 ──────────────────────────────────────
CREATE TABLE content_draft (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES project(id) ON DELETE CASCADE,
  version INTEGER NOT NULL CHECK (version >= 1),
  content_type TEXT NOT NULL CHECK (content_type IN ('short_video_script', 'social_post', 'video_copy')),
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  structured_sections TEXT NOT NULL DEFAULT '{}',  -- shots[] / hashtags[]
  strategy_id TEXT REFERENCES strategy_draft(id) ON DELETE SET NULL,
  prompt_run_id TEXT REFERENCES prompt_run(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL,
  UNIQUE (project_id, content_type, version)
);

-- ── 事实性主张：一条主张属于某一版内容 ─────────────────────────────────
CREATE TABLE claim (
  id TEXT PRIMARY KEY,
  content_id TEXT NOT NULL REFERENCES content_draft(id) ON DELETE CASCADE,
  seq INTEGER NOT NULL CHECK (seq >= 1),
  text TEXT NOT NULL CHECK (length(trim(text)) > 0),
  evidence_text TEXT NOT NULL DEFAULT '',
  claim_kind TEXT NOT NULL DEFAULT 'factual'
    CHECK (claim_kind IN ('factual', 'inference', 'missing_info')),
  review_status TEXT NOT NULL DEFAULT 'needs_review'
    CHECK (review_status IN ('needs_review', 'human_confirmed', 'rejected')),
  reviewer_note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (content_id, seq)
);

-- ── 主张↔来源：复合外键是"来源必须真实存在"的数据库级兜底 ───────────────
CREATE TABLE claim_source (
  claim_id TEXT NOT NULL REFERENCES claim(id) ON DELETE CASCADE,
  project_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  link_status TEXT NOT NULL CHECK (link_status IN ('candidate', 'validated')),
  created_at TEXT NOT NULL,
  PRIMARY KEY (claim_id, source_id),
  FOREIGN KEY (project_id, source_id)
    REFERENCES source_document(project_id, source_id) ON DELETE CASCADE
);

-- ── 程序发现的校验问题：必须留痕，不能静默丢弃 ──────────────────────────
CREATE TABLE validation_issue (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES project(id) ON DELETE CASCADE,
  content_id TEXT REFERENCES content_draft(id) ON DELETE CASCADE,
  claim_id TEXT REFERENCES claim(id) ON DELETE CASCADE,
  code TEXT NOT NULL CHECK (code IN (
    'source_id_not_found', 'source_id_malformed', 'duplicate_claim_merged',
    'model_emitted_review_status', 'claim_without_source', 'empty_model_field',
    'missing_information_detected')),
  source_id TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);

-- ── 事件流：生成 / 编辑 / 人工确认 / 导出，谁在何时做了什么 ───────────────
CREATE TABLE review_event (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES project(id) ON DELETE CASCADE,
  target_type TEXT NOT NULL CHECK (target_type IN (
    'project', 'source', 'strategy', 'content', 'claim', 'export')),
  target_id TEXT NOT NULL,
  target_version INTEGER,
  action TEXT NOT NULL CHECK (action IN ('generated', 'edited', 'marked_reviewed', 'exported')),
  before_status TEXT,
  after_status TEXT,
  before_text TEXT,
  after_text TEXT,
  actor_type TEXT NOT NULL CHECK (actor_type IN ('ai', 'human', 'system')),
  actor_label TEXT NOT NULL DEFAULT 'local_user',
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);

-- ── 导出记录：导出件里含多少条待核实，可事后追查 ────────────────────────
CREATE TABLE export_record (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES project(id) ON DELETE CASCADE,
  export_format TEXT NOT NULL CHECK (export_format IN ('markdown', 'docx')),
  file_path TEXT NOT NULL,
  file_sha256 TEXT NOT NULL DEFAULT '',
  strategy_version INTEGER,
  video_version INTEGER,
  copy_version INTEGER,
  post_version INTEGER,
  pending_claim_count INTEGER NOT NULL DEFAULT 0,
  total_claim_count INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);

-- ── 索引：待核实查询与版本查找是最热的两条 ─────────────────────────────
CREATE INDEX idx_claim_content_status ON claim(content_id, review_status);
CREATE INDEX idx_content_lookup ON content_draft(project_id, content_type, version DESC);
CREATE INDEX idx_prompt_run_project ON prompt_run(project_id, stage, created_at DESC);
CREATE INDEX idx_review_event_target ON review_event(target_type, target_id, created_at);
CREATE INDEX idx_validation_issue_content ON validation_issue(content_id, code);

-- ── 信息图谱：只收录"已人工确认"的说法，节点带生命周期字段 ─────────────
-- 为什么单独建表而不是每次现算：图谱是给人看的交付物，要能标"这条被引用过几次"，
-- 也要能在审核状态变化时被清理，不能是渲染时临时拼的列表。
CREATE TABLE info_node (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES project(id) ON DELETE CASCADE,
  claim_id TEXT REFERENCES claim(id) ON DELETE CASCADE,
  source_id TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL CHECK (length(trim(text)) > 0),
  kind TEXT NOT NULL DEFAULT 'factual'
    CHECK (kind IN ('factual', 'inference', 'missing_info')),
  hit_count INTEGER NOT NULL DEFAULT 0,
  embedding BLOB,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (project_id, claim_id)
);

CREATE TABLE info_edge (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES project(id) ON DELETE CASCADE,
  from_node TEXT NOT NULL REFERENCES info_node(id) ON DELETE CASCADE,
  to_node TEXT NOT NULL REFERENCES info_node(id) ON DELETE CASCADE,
  relation TEXT NOT NULL DEFAULT 'related'
    CHECK (relation IN ('same_source', 'related', 'supports', 'conflicts', 'extends')),
  weight REAL NOT NULL DEFAULT 0.5 CHECK (weight >= 0 AND weight <= 1),
  origin TEXT NOT NULL DEFAULT 'rule'
    CHECK (origin IN ('rule', 'model')),
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  UNIQUE (project_id, from_node, to_node, relation)
);

CREATE INDEX idx_info_node_project ON info_node(project_id, created_at DESC);
CREATE INDEX idx_info_edge_project ON info_edge(project_id, from_node);
