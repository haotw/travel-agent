-- ============================================================================
-- 途灵 RouteMind 旅行规划后端 —— PostgreSQL 业务表初始化脚本
--
-- 覆盖范围：4 张业务表（与 app/models 下的 ORM 模型一一对应）
--   users            用户表        app/models/user.py
--   conversation     会话表        app/models/conversation.py
--   message          消息表        app/models/message.py
--   itinerary_plans  行程清单表    app/models/itinerary_plan.py
--
-- 执行方式（任选其一）：
--   psql -h <host> -p 5432 -U <user> -d <db> -f init.sql
--   pgAdmin：连到目标库后打开本文件，全选执行
--
-- 使用说明：
--   1. 幂等：全部 IF NOT EXISTS，可重复执行；只建缺失的表/索引，不改动已有数据；
--      线上库若已由应用建过这些表，执行本脚本为无操作（no-op）
--   2. 不建库、不建扩展：目标库需先存在（即 .env 中 POSTGRES_DB 指向的库）
--   3. 主键 id / plan_id 由应用侧 Python 生成（uuid4），列上无 DEFAULT；
--      时间列同理，由应用写入 now()，列上无 DEFAULT——与模型定义严格一致
--   4. LangGraph 基础设施表（checkpoints / checkpoint_blobs / checkpoint_writes /
--      checkpoint_migrations / store / store_migrations）不在此文件中，它们由
--      langgraph 库的 setup() 在首次运行时自动建表并按库版本迁移，不要手写
--
-- 生成依据：由 app/models 模型经 SQLAlchemy 的 PostgreSQL 方言导出，
-- 并与线上库 information_schema / pg_indexes 实测结构逐列核对一致
-- ============================================================================


-- ========== 1. 用户表 ==========
CREATE TABLE IF NOT EXISTS users (  -- 建 users 表，已存在就跳过
    id            UUID NOT NULL,                 -- 主键：应用侧 uuid4 生成  -- 主键，UUID，不能为空
    username      VARCHAR(50),                   -- 通用账密登录用（可空）  -- 用户名，VARCHAR(50)
    email         VARCHAR(100),                  -- 邮箱登录用（可空）  -- 邮箱，VARCHAR(100)
    password_hash VARCHAR(255),                  -- 密码哈希（可空）  -- 密码的哈希，不存明文，VARCHAR(255)
    preferences   JSON,                          -- 用户偏好（唯一可空列）  -- preferences 列，JSON
    created_at    TIMESTAMP WITHOUT TIME ZONE NOT NULL,  -- 创建时间，TIMESTAMP WITHOUT TIME ZONE，不能为空
    updated_at    TIMESTAMP WITHOUT TIME ZONE NOT NULL,  -- 更新时间，TIMESTAMP WITHOUT TIME ZONE，不能为空
    PRIMARY KEY (id)  -- 表级约束
);  -- 这张表定义完了

CREATE UNIQUE INDEX IF NOT EXISTS ix_users_username ON users (username);  -- 建索引，按这几列查询会快很多
CREATE UNIQUE INDEX IF NOT EXISTS ix_users_email ON users (email);  -- 建索引，按这几列查询会快很多


-- ========== 2. 会话表 ==========
CREATE TABLE IF NOT EXISTS conversation (  -- 建 conversation 表，已存在就跳过
    id          UUID NOT NULL,  -- 主键，UUID，不能为空
    user_id     UUID NOT NULL,                   -- 归属用户  -- 属于哪个用户，UUID，不能为空
    title       VARCHAR(200) NOT NULL,  -- 标题，VARCHAR(200)，不能为空
    status      VARCHAR(20) NOT NULL,            -- active / archived / deleted（软删只改这一列）  -- 状态，VARCHAR(20)，不能为空
    extra_info  JSON NOT NULL,  -- 附加信息，比如卡片数据，JSON，不能为空
    created_at  TIMESTAMP WITH TIME ZONE NOT NULL,  -- 创建时间，TIMESTAMP WITH TIME ZONE，不能为空
    updated_at  TIMESTAMP WITH TIME ZONE NOT NULL,  -- 更新时间，TIMESTAMP WITH TIME ZONE，不能为空
    PRIMARY KEY (id),  -- 表级约束
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE  -- 表级约束
);  -- 这张表定义完了

CREATE INDEX IF NOT EXISTS ix_conversation_user_id ON conversation (user_id);  -- 建索引，按这几列查询会快很多
CREATE INDEX IF NOT EXISTS ix_conversation_status ON conversation (status);  -- 建索引，按这几列查询会快很多


-- ========== 3. 行程清单表 ==========
CREATE TABLE IF NOT EXISTS itinerary_plans (  -- 建 itinerary_plans 表，已存在就跳过
    plan_id         VARCHAR(36) NOT NULL,        -- 业务层生成的 plan_id（UUID 字符串）  -- plan_id 列，VARCHAR(36)，不能为空
    conversation_id UUID NOT NULL,               -- 对应前端契约的 sessionId（LangGraph thread_id）  -- 属于哪个会话，UUID，不能为空
    plan_data       JSON NOT NULL,               -- 完整结构化行程（title + itinerary_list）  -- 清单内容，整份存成 JSON，JSON，不能为空
    status          INTEGER NOT NULL,            -- 1 成功 / 2 失败  -- 状态，INTEGER，不能为空
    created_at      TIMESTAMP WITH TIME ZONE NOT NULL,  -- 创建时间，TIMESTAMP WITH TIME ZONE，不能为空
    PRIMARY KEY (plan_id),  -- 表级约束
    FOREIGN KEY (conversation_id) REFERENCES conversation (id) ON DELETE CASCADE  -- 表级约束
);  -- 这张表定义完了

CREATE INDEX IF NOT EXISTS ix_itinerary_plans_conversation_id ON itinerary_plans (conversation_id);  -- 建索引，按这几列查询会快很多
CREATE INDEX IF NOT EXISTS ix_itinerary_plans_plan_id ON itinerary_plans (plan_id);  -- 与主键重复，保持与模型定义（index=True）一致  -- 建索引，按这几列查询会快很多


-- ========== 4. 消息表 ==========
CREATE TABLE IF NOT EXISTS message (  -- 建 message 表，已存在就跳过
    id              UUID NOT NULL,  -- 主键，UUID，不能为空
    conversation_id UUID NOT NULL,  -- 属于哪个会话，UUID，不能为空
    role            VARCHAR(20) NOT NULL,        -- user / assistant / system  -- 谁说的（user / assistant），VARCHAR(20)，不能为空
    content         TEXT NOT NULL,               -- 消息正文（超长时仅存摘要，全文在 extra_info.original）  -- 消息内容，TEXT，不能为空
    extra_info      JSON NOT NULL,               -- 含 skill_ui 卡片帧、摘要全文等  -- 附加信息，比如卡片数据，JSON，不能为空
    created_at      TIMESTAMP WITHOUT TIME ZONE NOT NULL,  -- 创建时间，TIMESTAMP WITHOUT TIME ZONE，不能为空
    PRIMARY KEY (id),  -- 表级约束
    FOREIGN KEY (conversation_id) REFERENCES conversation (id) ON DELETE CASCADE  -- 表级约束
);  -- 这张表定义完了

CREATE INDEX IF NOT EXISTS ix_message_conversation_id ON message (conversation_id);  -- 建索引，按这几列查询会快很多
CREATE INDEX IF NOT EXISTS ix_message_role ON message (role);  -- 建索引，按这几列查询会快很多
CREATE INDEX IF NOT EXISTS ix_message_created_at ON message (created_at);  -- 建索引，按这几列查询会快很多
