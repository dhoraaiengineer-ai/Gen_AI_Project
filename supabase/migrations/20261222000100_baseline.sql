-- Baseline: the FinAgent schema as of Alembic revision 0004 (ADR-041).
-- Generated with `alembic upgrade head --sql` and stripped of Alembic bookkeeping. Do not edit:
-- change the schema with a new migration (`npx supabase migration new <name>`).
-- Portable: runs on the Supabase CLI database and on plain PostgreSQL 17 + pgvector.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE a2a_messages (
    message_id VARCHAR(40) NOT NULL, 
    type VARCHAR(10) NOT NULL, 
    request_id VARCHAR(64) NOT NULL, 
    trace_id VARCHAR(32) NOT NULL, 
    correlation_id VARCHAR(40), 
    source_agent VARCHAR(40) NOT NULL, 
    target_agent VARCHAR(40) NOT NULL, 
    task VARCHAR(60) NOT NULL, 
    priority VARCHAR(6) NOT NULL, 
    attempt INTEGER NOT NULL, 
    latency_ms FLOAT, 
    payload_summary JSONB NOT NULL, 
    error JSONB, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_a2a_messages PRIMARY KEY (message_id), 
    CONSTRAINT ck_a2a_messages_priority CHECK (priority IN ('low', 'normal', 'high')), 
    CONSTRAINT ck_a2a_messages_type CHECK (type IN ('request', 'response', 'error')), 
    CONSTRAINT ck_a2a_messages_attempt CHECK (attempt >= 1)
);

CREATE INDEX ix_a2a_messages_correlation ON a2a_messages (correlation_id);

CREATE INDEX ix_a2a_messages_created_at ON a2a_messages (created_at);

CREATE INDEX ix_a2a_messages_request ON a2a_messages (request_id);

CREATE TABLE agent_events (
    id BIGSERIAL NOT NULL, 
    request_id VARCHAR(64) NOT NULL, 
    user_id UUID, 
    event_type VARCHAR(30) NOT NULL, 
    agent VARCHAR(20), 
    payload JSONB NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_agent_events PRIMARY KEY (id)
);

CREATE INDEX ix_agent_events_created_at ON agent_events (created_at);

CREATE INDEX ix_agent_events_request ON agent_events (request_id, id);

CREATE TABLE agent_runs (
    id UUID NOT NULL, 
    request_id VARCHAR(64) NOT NULL, 
    trace_id VARCHAR(32), 
    thread_id VARCHAR(64), 
    user_id UUID, 
    agent VARCHAR(20) NOT NULL, 
    task VARCHAR(60) NOT NULL, 
    status VARCHAR(10) NOT NULL, 
    started_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    finished_at TIMESTAMP WITH TIME ZONE, 
    duration_ms FLOAT, 
    confidence FLOAT, 
    tool_calls INTEGER NOT NULL, 
    tokens_in INTEGER NOT NULL, 
    tokens_out INTEGER NOT NULL, 
    cost_usd NUMERIC(12, 6) NOT NULL, 
    models_used JSONB NOT NULL, 
    error VARCHAR(500), 
    CONSTRAINT pk_agent_runs PRIMARY KEY (id), 
    CONSTRAINT ck_agent_runs_status CHECK (status IN ('running', 'ok', 'partial', 'failed', 'skipped')), 
    CONSTRAINT ck_agent_runs_confidence CHECK (confidence IS NULL OR confidence BETWEEN 0 AND 1), 
    CONSTRAINT ck_agent_runs_usage CHECK (tokens_in >= 0 AND tokens_out >= 0 AND cost_usd >= 0)
);

CREATE INDEX ix_agent_runs_agent_started ON agent_runs (agent, started_at);

CREATE INDEX ix_agent_runs_request ON agent_runs (request_id);

CREATE TABLE audit_logs (
    id BIGSERIAL NOT NULL, 
    request_id VARCHAR(64), 
    trace_id VARCHAR(32), 
    user_id UUID, 
    user_role VARCHAR(30), 
    action VARCHAR(60) NOT NULL, 
    resource VARCHAR(120), 
    decision VARCHAR(20) NOT NULL, 
    reason VARCHAR(500), 
    details JSONB NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_audit_logs PRIMARY KEY (id)
);

CREATE INDEX ix_audit_logs_created_at ON audit_logs (created_at);

CREATE INDEX ix_audit_logs_request ON audit_logs (request_id);

CREATE INDEX ix_audit_logs_user_created ON audit_logs (user_id, created_at);

CREATE TABLE conversations (
    id UUID NOT NULL, 
    user_id UUID NOT NULL, 
    title VARCHAR(200) NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_conversations PRIMARY KEY (id)
);

CREATE INDEX ix_conversations_user_updated ON conversations (user_id, updated_at);

CREATE TABLE customers (
    id UUID NOT NULL, 
    customer_code VARCHAR(9) NOT NULL, 
    full_name VARCHAR(120) NOT NULL, 
    email VARCHAR(160) NOT NULL, 
    phone VARCHAR(32), 
    segment VARCHAR(20) NOT NULL, 
    home_country VARCHAR(2) NOT NULL, 
    home_city VARCHAR(60) NOT NULL, 
    kyc_risk VARCHAR(6) NOT NULL, 
    date_of_birth DATE, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_customers PRIMARY KEY (id), 
    CONSTRAINT ck_customers_code_format CHECK (customer_code ~ '^CU-[0-9]{6}$'), 
    CONSTRAINT ck_customers_kyc_risk CHECK (kyc_risk IN ('low', 'medium', 'high')), 
    CONSTRAINT uq_customers_customer_code UNIQUE (customer_code)
);

CREATE TABLE documents (
    id UUID NOT NULL, 
    source VARCHAR(300) NOT NULL, 
    source_type VARCHAR(20) NOT NULL, 
    title VARCHAR(300) NOT NULL, 
    doc_type VARCHAR(12) NOT NULL, 
    ticker VARCHAR(10), 
    fiscal_period VARCHAR(12), 
    classification VARCHAR(12) NOT NULL, 
    effective_date DATE, 
    expiry_date DATE, 
    content_hash VARCHAR(64) NOT NULL, 
    status VARCHAR(12) NOT NULL, 
    strategy VARCHAR(20) NOT NULL, 
    embedding_model VARCHAR(80) NOT NULL, 
    chunk_count INTEGER NOT NULL, 
    page_count INTEGER, 
    uploaded_by UUID, 
    error VARCHAR(500), 
    metadata JSONB NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_documents PRIMARY KEY (id), 
    CONSTRAINT ck_documents_classification CHECK (classification IN ('public', 'internal', 'restricted', 'confidential')), 
    CONSTRAINT ck_documents_doc_type CHECK (doc_type IN ('filing', 'statement', 'research', 'policy', 'regulation', 'contract', 'news', 'internal')), 
    CONSTRAINT ck_documents_status CHECK (status IN ('processing', 'ready', 'failed', 'needs_ocr')), 
    CONSTRAINT ck_documents_date_order CHECK (expiry_date IS NULL OR effective_date IS NULL OR expiry_date >= effective_date), 
    CONSTRAINT uq_documents_source UNIQUE (source)
);

CREATE INDEX ix_documents_content_hash ON documents (content_hash);

CREATE INDEX ix_documents_filters ON documents (doc_type, ticker, fiscal_period);

CREATE TABLE instruments (
    id SERIAL NOT NULL, 
    ticker VARCHAR(10) NOT NULL, 
    name VARCHAR(200) NOT NULL, 
    asset_class VARCHAR(20) NOT NULL, 
    sector VARCHAR(60) NOT NULL, 
    industry VARCHAR(80), 
    country VARCHAR(2) NOT NULL, 
    currency VARCHAR(3) NOT NULL, 
    exchange VARCHAR(20), 
    cusip VARCHAR(9), 
    market_cap_usd NUMERIC(20, 2), 
    is_active BOOLEAN NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_instruments PRIMARY KEY (id), 
    CONSTRAINT ck_instruments_asset_class CHECK (asset_class IN ('equity', 'etf', 'bond', 'cash', 'commodity', 'index')), 
    CONSTRAINT ck_instruments_currency CHECK (currency IN ('USD', 'EUR', 'GBP', 'JPY', 'SGD')), 
    CONSTRAINT ck_instruments_ticker_format CHECK (ticker ~ '^[A-Z][A-Z0-9.\-]{0,9}$'), 
    CONSTRAINT uq_instruments_cusip UNIQUE (cusip), 
    CONSTRAINT uq_instruments_ticker UNIQUE (ticker)
);

CREATE INDEX ix_instruments_sector ON instruments (sector);

CREATE TABLE kb_state (
    id SMALLSERIAL NOT NULL, 
    version BIGINT NOT NULL, 
    embedding_model VARCHAR(80) NOT NULL, 
    embedding_dimensions INTEGER NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_kb_state PRIMARY KEY (id), 
    CONSTRAINT ck_kb_state_singleton CHECK (id = 1)
);

CREATE TABLE mcp_tool_calls (
    id BIGSERIAL NOT NULL, 
    request_id VARCHAR(64), 
    trace_id VARCHAR(32), 
    agent VARCHAR(20), 
    server VARCHAR(20) NOT NULL, 
    tool VARCHAR(60) NOT NULL, 
    user_role VARCHAR(30), 
    status VARCHAR(8) NOT NULL, 
    duration_ms FLOAT NOT NULL, 
    input_summary JSONB NOT NULL, 
    error_code VARCHAR(40), 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_mcp_tool_calls PRIMARY KEY (id), 
    CONSTRAINT ck_mcp_tool_calls_status CHECK (status IN ('ok', 'error', 'denied', 'timeout'))
);

CREATE INDEX ix_mcp_tool_calls_created_at ON mcp_tool_calls (created_at);

CREATE INDEX ix_mcp_tool_calls_request ON mcp_tool_calls (request_id);

CREATE INDEX ix_mcp_tool_calls_tool_created ON mcp_tool_calls (tool, created_at);

CREATE TABLE ml_predictions (
    id BIGSERIAL NOT NULL, 
    model_name VARCHAR(40) NOT NULL, 
    model_version VARCHAR(40) NOT NULL, 
    target VARCHAR(60) NOT NULL, 
    subject VARCHAR(40) NOT NULL, 
    horizon VARCHAR(20) NOT NULL, 
    prediction FLOAT NOT NULL, 
    lower_bound FLOAT, 
    upper_bound FLOAT, 
    confidence FLOAT, 
    details JSONB NOT NULL, 
    request_id VARCHAR(64), 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_ml_predictions PRIMARY KEY (id), 
    CONSTRAINT ck_ml_predictions_confidence_range CHECK (confidence IS NULL OR confidence BETWEEN 0 AND 1), 
    CONSTRAINT ck_ml_predictions_interval CHECK (lower_bound IS NULL OR upper_bound IS NULL OR lower_bound <= upper_bound)
);

CREATE INDEX ix_ml_predictions_created_at ON ml_predictions (created_at);

CREATE INDEX ix_ml_predictions_model_subject ON ml_predictions (model_name, subject);

CREATE TABLE notifications (
    id BIGSERIAL NOT NULL, 
    user_id UUID, 
    target_role VARCHAR(30), 
    kind VARCHAR(30) NOT NULL, 
    severity VARCHAR(8) NOT NULL, 
    title VARCHAR(200) NOT NULL, 
    body TEXT, 
    link VARCHAR(300), 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_notifications PRIMARY KEY (id), 
    CONSTRAINT ck_notifications_severity CHECK (severity IN ('info', 'warning', 'critical'))
);

CREATE INDEX ix_notifications_created_at ON notifications (created_at);

CREATE INDEX ix_notifications_user_created ON notifications (user_id, created_at);

CREATE TABLE permissions (
    name VARCHAR(60) NOT NULL, 
    description VARCHAR(300) NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_permissions PRIMARY KEY (name), 
    CONSTRAINT ck_permissions_name_format CHECK (name ~ '^[a-z_]+:[a-z_*]+$')
);

CREATE TABLE roles (
    name VARCHAR(30) NOT NULL, 
    description VARCHAR(300) NOT NULL, 
    rank INTEGER NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_roles PRIMARY KEY (name), 
    CONSTRAINT ck_roles_name CHECK (name IN ('admin', 'risk_manager', 'compliance_officer', 'portfolio_manager', 'analyst', 'fraud_analyst', 'viewer'))
);

CREATE TABLE seed_state (
    id SMALLSERIAL NOT NULL, 
    version VARCHAR(40) NOT NULL, 
    row_counts JSONB NOT NULL, 
    seeded_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_seed_state PRIMARY KEY (id), 
    CONSTRAINT ck_seed_state_singleton CHECK (id = 1)
);

CREATE TABLE accounts (
    id UUID NOT NULL, 
    customer_id UUID NOT NULL, 
    account_number VARCHAR(20) NOT NULL, 
    account_type VARCHAR(10) NOT NULL, 
    currency VARCHAR(3) NOT NULL, 
    balance NUMERIC(20, 2) NOT NULL, 
    status VARCHAR(8) NOT NULL, 
    opened_at DATE NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_accounts PRIMARY KEY (id), 
    CONSTRAINT ck_accounts_account_type CHECK (account_type IN ('checking', 'savings', 'card', 'brokerage')), 
    CONSTRAINT ck_accounts_currency CHECK (currency IN ('USD', 'EUR', 'GBP', 'JPY', 'SGD')), 
    CONSTRAINT ck_accounts_status CHECK (status IN ('active', 'frozen', 'closed')), 
    CONSTRAINT fk_accounts_customer_id_customers FOREIGN KEY(customer_id) REFERENCES customers (id) ON DELETE CASCADE, 
    CONSTRAINT uq_accounts_account_number UNIQUE (account_number)
);

CREATE INDEX ix_accounts_customer_id ON accounts (customer_id);

CREATE TABLE benchmarks (
    id SERIAL NOT NULL, 
    code VARCHAR(20) NOT NULL, 
    name VARCHAR(120) NOT NULL, 
    description VARCHAR(500), 
    instrument_id INTEGER NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_benchmarks PRIMARY KEY (id), 
    CONSTRAINT fk_benchmarks_instrument_id_instruments FOREIGN KEY(instrument_id) REFERENCES instruments (id) ON DELETE RESTRICT, 
    CONSTRAINT uq_benchmarks_code UNIQUE (code), 
    CONSTRAINT uq_benchmarks_instrument_id UNIQUE (instrument_id)
);

CREATE TABLE document_chunks (
    id VARCHAR(64) NOT NULL, 
    document_id UUID NOT NULL, 
    parent_id VARCHAR(64), 
    ordinal INTEGER NOT NULL, 
    level VARCHAR(8) NOT NULL, 
    strategy VARCHAR(20) NOT NULL, 
    content TEXT NOT NULL, 
    context_header VARCHAR(500) NOT NULL, 
    location JSONB NOT NULL, 
    token_count INTEGER NOT NULL, 
    content_hash VARCHAR(64) NOT NULL, 
    embedding VECTOR(1536), 
    tsv TSVECTOR GENERATED ALWAYS AS (to_tsvector('english', coalesce(context_header, '') || ' ' || content)) STORED NOT NULL, 
    doc_type VARCHAR(12) NOT NULL, 
    ticker VARCHAR(10), 
    fiscal_period VARCHAR(12), 
    classification VARCHAR(12) NOT NULL, 
    effective_date DATE, 
    expiry_date DATE, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_document_chunks PRIMARY KEY (id), 
    CONSTRAINT ck_document_chunks_classification CHECK (classification IN ('public', 'internal', 'restricted', 'confidential')), 
    CONSTRAINT ck_document_chunks_doc_type CHECK (doc_type IN ('filing', 'statement', 'research', 'policy', 'regulation', 'contract', 'news', 'internal')), 
    CONSTRAINT ck_document_chunks_level CHECK (level IN ('leaf', 'parent', 'child', 'summary', 'section')), 
    CONSTRAINT ck_document_chunks_token_count CHECK (token_count >= 0), 
    CONSTRAINT fk_document_chunks_document_id_documents FOREIGN KEY(document_id) REFERENCES documents (id) ON DELETE CASCADE, 
    CONSTRAINT fk_document_chunks_parent_id_document_chunks FOREIGN KEY(parent_id) REFERENCES document_chunks (id) ON DELETE CASCADE
);

CREATE INDEX ix_document_chunks_document ON document_chunks (document_id, ordinal);

CREATE INDEX ix_document_chunks_embedding ON document_chunks USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64);

CREATE INDEX ix_document_chunks_filters ON document_chunks (classification, doc_type, ticker, fiscal_period);

CREATE INDEX ix_document_chunks_parent_id ON document_chunks (parent_id);

CREATE INDEX ix_document_chunks_tsv ON document_chunks USING gin (tsv);

CREATE TABLE financial_statements (
    id SERIAL NOT NULL, 
    instrument_id INTEGER NOT NULL, 
    fiscal_year INTEGER NOT NULL, 
    fiscal_period VARCHAR(2) NOT NULL, 
    period_end DATE NOT NULL, 
    currency VARCHAR(3) NOT NULL, 
    revenue NUMERIC(20, 2) NOT NULL, 
    cost_of_revenue NUMERIC(20, 2) NOT NULL, 
    gross_profit NUMERIC(20, 2) NOT NULL, 
    operating_income NUMERIC(20, 2) NOT NULL, 
    net_income NUMERIC(20, 2) NOT NULL, 
    ebitda NUMERIC(20, 2) NOT NULL, 
    interest_expense NUMERIC(20, 2) NOT NULL, 
    total_assets NUMERIC(20, 2) NOT NULL, 
    total_liabilities NUMERIC(20, 2) NOT NULL, 
    total_equity NUMERIC(20, 2) NOT NULL, 
    current_assets NUMERIC(20, 2) NOT NULL, 
    current_liabilities NUMERIC(20, 2) NOT NULL, 
    total_debt NUMERIC(20, 2) NOT NULL, 
    cash NUMERIC(20, 2) NOT NULL, 
    operating_cash_flow NUMERIC(20, 2) NOT NULL, 
    capex NUMERIC(20, 2) NOT NULL, 
    shares_outstanding NUMERIC(20, 0) NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_financial_statements PRIMARY KEY (id), 
    CONSTRAINT ck_financial_statements_fiscal_period CHECK (fiscal_period IN ('FY', 'Q1', 'Q2', 'Q3', 'Q4')), 
    CONSTRAINT ck_financial_statements_fiscal_year CHECK (fiscal_year BETWEEN 1990 AND 2100), 
    CONSTRAINT ck_financial_statements_revenue_nonneg CHECK (revenue >= 0), 
    CONSTRAINT ck_financial_statements_assets_nonneg CHECK (total_assets >= 0), 
    CONSTRAINT fk_financial_statements_instrument_id_instruments FOREIGN KEY(instrument_id) REFERENCES instruments (id) ON DELETE CASCADE, 
    CONSTRAINT uq_financial_statements_instrument_id_fiscal_year_fiscal_period UNIQUE (instrument_id, fiscal_year, fiscal_period)
);

CREATE INDEX ix_financial_statements_instrument_id ON financial_statements (instrument_id);

CREATE TABLE market_data (
    instrument_id INTEGER NOT NULL, 
    trade_date DATE NOT NULL, 
    open NUMERIC(18, 6) NOT NULL, 
    high NUMERIC(18, 6) NOT NULL, 
    low NUMERIC(18, 6) NOT NULL, 
    close NUMERIC(18, 6) NOT NULL, 
    adj_close NUMERIC(18, 6) NOT NULL, 
    volume BIGINT NOT NULL, 
    CONSTRAINT pk_market_data PRIMARY KEY (instrument_id, trade_date), 
    CONSTRAINT ck_market_data_high_ge_low CHECK (high >= low), 
    CONSTRAINT ck_market_data_positive_prices CHECK (open > 0 AND high > 0 AND low > 0 AND close > 0), 
    CONSTRAINT ck_market_data_volume_nonneg CHECK (volume >= 0), 
    CONSTRAINT fk_market_data_instrument_id_instruments FOREIGN KEY(instrument_id) REFERENCES instruments (id) ON DELETE CASCADE
);

CREATE INDEX ix_market_data_trade_date ON market_data (trade_date);

CREATE TABLE messages (
    id BIGSERIAL NOT NULL, 
    conversation_id UUID NOT NULL, 
    role VARCHAR(10) NOT NULL, 
    content TEXT NOT NULL, 
    request_id VARCHAR(64), 
    metadata JSONB NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_messages PRIMARY KEY (id), 
    CONSTRAINT ck_messages_role CHECK (role IN ('user', 'assistant', 'system')), 
    CONSTRAINT fk_messages_conversation_id_conversations FOREIGN KEY(conversation_id) REFERENCES conversations (id) ON DELETE CASCADE
);

CREATE INDEX ix_messages_conversation ON messages (conversation_id, id);

CREATE INDEX ix_messages_created_at ON messages (created_at);

CREATE TABLE notification_reads (
    notification_id BIGINT NOT NULL, 
    user_id UUID NOT NULL, 
    read_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    CONSTRAINT pk_notification_reads PRIMARY KEY (notification_id, user_id), 
    CONSTRAINT fk_notification_reads_notification_id_notifications FOREIGN KEY(notification_id) REFERENCES notifications (id) ON DELETE CASCADE
);

CREATE TABLE role_permissions (
    role VARCHAR(30) NOT NULL, 
    permission VARCHAR(60) NOT NULL, 
    CONSTRAINT pk_role_permissions PRIMARY KEY (role, permission), 
    CONSTRAINT fk_role_permissions_permission_permissions FOREIGN KEY(permission) REFERENCES permissions (name) ON DELETE CASCADE, 
    CONSTRAINT fk_role_permissions_role_roles FOREIGN KEY(role) REFERENCES roles (name) ON DELETE CASCADE
);

CREATE TABLE users (
    id UUID NOT NULL, 
    email VARCHAR(160) NOT NULL, 
    display_name VARCHAR(120), 
    role VARCHAR(30) NOT NULL, 
    is_active BOOLEAN NOT NULL, 
    last_seen_at TIMESTAMP WITH TIME ZONE, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_users PRIMARY KEY (id), 
    CONSTRAINT fk_users_role_roles FOREIGN KEY(role) REFERENCES roles (name) ON DELETE RESTRICT, 
    CONSTRAINT uq_users_email UNIQUE (email)
);

CREATE TABLE portfolios (
    id SERIAL NOT NULL, 
    code VARCHAR(24) NOT NULL, 
    name VARCHAR(120) NOT NULL, 
    strategy VARCHAR(300) NOT NULL, 
    base_currency VARCHAR(3) NOT NULL, 
    benchmark_id INTEGER, 
    cash NUMERIC(20, 2) NOT NULL, 
    inception_date DATE NOT NULL, 
    manager_name VARCHAR(120), 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_portfolios PRIMARY KEY (id), 
    CONSTRAINT ck_portfolios_base_currency CHECK (base_currency IN ('USD', 'EUR', 'GBP', 'JPY', 'SGD')), 
    CONSTRAINT ck_portfolios_code_format CHECK (code ~ '^PF-[A-Z0-9\-]{1,20}$'), 
    CONSTRAINT ck_portfolios_cash_nonneg CHECK (cash >= 0), 
    CONSTRAINT fk_portfolios_benchmark_id_benchmarks FOREIGN KEY(benchmark_id) REFERENCES benchmarks (id) ON DELETE SET NULL, 
    CONSTRAINT uq_portfolios_code UNIQUE (code)
);

CREATE TABLE transactions (
    id BIGSERIAL NOT NULL, 
    transaction_ref VARCHAR(12) NOT NULL, 
    account_id UUID NOT NULL, 
    ts TIMESTAMP WITH TIME ZONE NOT NULL, 
    amount NUMERIC(20, 2) NOT NULL, 
    currency VARCHAR(3) NOT NULL, 
    merchant VARCHAR(80) NOT NULL, 
    merchant_category VARCHAR(20) NOT NULL, 
    channel VARCHAR(10) NOT NULL, 
    country VARCHAR(2) NOT NULL, 
    city VARCHAR(60) NOT NULL, 
    latitude FLOAT NOT NULL, 
    longitude FLOAT NOT NULL, 
    device_id VARCHAR(40) NOT NULL, 
    is_new_device BOOLEAN NOT NULL, 
    is_fraud BOOLEAN, 
    fraud_type VARCHAR(20), 
    CONSTRAINT pk_transactions PRIMARY KEY (id), 
    CONSTRAINT ck_transactions_channel CHECK (channel IN ('pos', 'online', 'atm', 'transfer', 'mobile')), 
    CONSTRAINT ck_transactions_currency CHECK (currency IN ('USD', 'EUR', 'GBP', 'JPY', 'SGD')), 
    CONSTRAINT ck_transactions_fraud_type CHECK (fraud_type IS NULL OR fraud_type IN ('card_testing', 'account_takeover', 'geo_anomaly', 'velocity_burst', 'high_value')), 
    CONSTRAINT ck_transactions_merchant_category CHECK (merchant_category IN ('grocery', 'restaurants', 'fuel', 'travel', 'electronics', 'fashion', 'utilities', 'entertainment', 'health', 'gambling', 'crypto', 'money_transfer', 'jewelry', 'digital_goods')), 
    CONSTRAINT ck_transactions_ref_format CHECK (transaction_ref ~ '^TX-[0-9]{6,9}$'), 
    CONSTRAINT ck_transactions_amount_positive CHECK (amount > 0), 
    CONSTRAINT fk_transactions_account_id_accounts FOREIGN KEY(account_id) REFERENCES accounts (id) ON DELETE CASCADE, 
    CONSTRAINT uq_transactions_transaction_ref UNIQUE (transaction_ref)
);

CREATE INDEX ix_transactions_account_ts ON transactions (account_id, ts);

CREATE INDEX ix_transactions_ts ON transactions (ts);

CREATE TABLE approvals (
    id UUID NOT NULL, 
    idempotency_key VARCHAR(128) NOT NULL, 
    thread_id VARCHAR(64) NOT NULL, 
    request_id VARCHAR(64) NOT NULL, 
    portfolio_id INTEGER, 
    status VARCHAR(10) NOT NULL, 
    reasons JSONB NOT NULL, 
    proposal JSONB NOT NULL, 
    total_value NUMERIC(20, 2) NOT NULL, 
    requested_by UUID, 
    decided_by UUID, 
    decided_at TIMESTAMP WITH TIME ZONE, 
    decision_note TEXT, 
    expires_at TIMESTAMP WITH TIME ZONE DEFAULT now() + interval '24 hours' NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_approvals PRIMARY KEY (id), 
    CONSTRAINT ck_approvals_decision_consistency CHECK ((status = 'pending') = (decided_at IS NULL) OR status = 'expired'), 
    CONSTRAINT ck_approvals_status CHECK (status IN ('pending', 'approved', 'rejected', 'expired')), 
    CONSTRAINT fk_approvals_portfolio_id_portfolios FOREIGN KEY(portfolio_id) REFERENCES portfolios (id) ON DELETE SET NULL, 
    CONSTRAINT uq_approvals_idempotency_key UNIQUE (idempotency_key)
);

CREATE INDEX ix_approvals_status_expires ON approvals (status, expires_at);

CREATE INDEX ix_approvals_thread_id ON approvals (thread_id);

CREATE TABLE fraud_predictions (
    id BIGSERIAL NOT NULL, 
    transaction_id BIGINT NOT NULL, 
    model_version VARCHAR(40) NOT NULL, 
    probability FLOAT NOT NULL, 
    anomaly_score FLOAT, 
    risk_level VARCHAR(8) NOT NULL, 
    reason_codes JSONB NOT NULL, 
    request_id VARCHAR(64), 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_fraud_predictions PRIMARY KEY (id), 
    CONSTRAINT ck_fraud_predictions_risk_level CHECK (risk_level IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')), 
    CONSTRAINT ck_fraud_predictions_probability_range CHECK (probability BETWEEN 0 AND 1), 
    CONSTRAINT fk_fraud_predictions_transaction_id_transactions FOREIGN KEY(transaction_id) REFERENCES transactions (id) ON DELETE CASCADE
);

CREATE INDEX ix_fraud_predictions_created_at ON fraud_predictions (created_at);

CREATE INDEX ix_fraud_predictions_tx ON fraud_predictions (transaction_id);

CREATE TABLE holdings (
    portfolio_id INTEGER NOT NULL, 
    instrument_id INTEGER NOT NULL, 
    as_of_date DATE NOT NULL, 
    quantity NUMERIC(20, 6) NOT NULL, 
    avg_cost NUMERIC(18, 6) NOT NULL, 
    CONSTRAINT pk_holdings PRIMARY KEY (portfolio_id, instrument_id, as_of_date), 
    CONSTRAINT ck_holdings_avg_cost_positive CHECK (avg_cost > 0), 
    CONSTRAINT ck_holdings_quantity_positive CHECK (quantity > 0), 
    CONSTRAINT fk_holdings_instrument_id_instruments FOREIGN KEY(instrument_id) REFERENCES instruments (id) ON DELETE RESTRICT, 
    CONSTRAINT fk_holdings_portfolio_id_portfolios FOREIGN KEY(portfolio_id) REFERENCES portfolios (id) ON DELETE CASCADE
);

CREATE INDEX ix_holdings_portfolio_date ON holdings (portfolio_id, as_of_date);

CREATE TABLE risk_limits (
    id SERIAL NOT NULL, 
    portfolio_id INTEGER, 
    limit_type VARCHAR(20) NOT NULL, 
    scope VARCHAR(60), 
    threshold NUMERIC(12, 6) NOT NULL, 
    severity VARCHAR(10) NOT NULL, 
    policy_reference VARCHAR(200), 
    active BOOLEAN NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_risk_limits PRIMARY KEY (id), 
    CONSTRAINT ck_risk_limits_limit_type CHECK (limit_type IN ('single_name', 'sector', 'var_95_1d', 'max_drawdown', 'liquidity', 'restricted')), 
    CONSTRAINT ck_risk_limits_severity CHECK (severity IN ('warning', 'hard')), 
    CONSTRAINT ck_risk_limits_threshold_nonneg CHECK (threshold >= 0), 
    CONSTRAINT fk_risk_limits_portfolio_id_portfolios FOREIGN KEY(portfolio_id) REFERENCES portfolios (id) ON DELETE CASCADE, 
    CONSTRAINT uq_risk_limits_portfolio_id_limit_type_scope UNIQUE (portfolio_id, limit_type, scope)
);

CREATE INDEX ix_risk_limits_portfolio_id ON risk_limits (portfolio_id);

CREATE TABLE risk_scores (
    id SERIAL NOT NULL, 
    portfolio_id INTEGER NOT NULL, 
    as_of_date DATE NOT NULL, 
    model_version VARCHAR(40) NOT NULL, 
    score FLOAT NOT NULL, 
    category VARCHAR(8) NOT NULL, 
    confidence FLOAT NOT NULL, 
    features JSONB NOT NULL, 
    feature_importance JSONB NOT NULL, 
    request_id VARCHAR(64), 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_risk_scores PRIMARY KEY (id), 
    CONSTRAINT ck_risk_scores_category CHECK (category IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')), 
    CONSTRAINT ck_risk_scores_confidence_range CHECK (confidence BETWEEN 0 AND 1), 
    CONSTRAINT ck_risk_scores_score_range CHECK (score BETWEEN 0 AND 100), 
    CONSTRAINT fk_risk_scores_portfolio_id_portfolios FOREIGN KEY(portfolio_id) REFERENCES portfolios (id) ON DELETE CASCADE
);

CREATE INDEX ix_risk_scores_created_at ON risk_scores (created_at);

CREATE INDEX ix_risk_scores_portfolio_asof ON risk_scores (portfolio_id, as_of_date);

CREATE TABLE trades (
    id SERIAL NOT NULL, 
    portfolio_id INTEGER NOT NULL, 
    instrument_id INTEGER NOT NULL, 
    trade_date DATE NOT NULL, 
    side VARCHAR(4) NOT NULL, 
    quantity NUMERIC(20, 6) NOT NULL, 
    price NUMERIC(18, 6) NOT NULL, 
    fees NUMERIC(20, 2) NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_trades PRIMARY KEY (id), 
    CONSTRAINT ck_trades_side CHECK (side IN ('BUY', 'SELL')), 
    CONSTRAINT ck_trades_amounts CHECK (quantity > 0 AND price > 0 AND fees >= 0), 
    CONSTRAINT fk_trades_instrument_id_instruments FOREIGN KEY(instrument_id) REFERENCES instruments (id) ON DELETE RESTRICT, 
    CONSTRAINT fk_trades_portfolio_id_portfolios FOREIGN KEY(portfolio_id) REFERENCES portfolios (id) ON DELETE CASCADE
);

CREATE INDEX ix_trades_created_at ON trades (created_at);

CREATE INDEX ix_trades_portfolio_date ON trades (portfolio_id, trade_date);

CREATE TABLE orders (
    id UUID NOT NULL, 
    portfolio_id INTEGER NOT NULL, 
    instrument_id INTEGER NOT NULL, 
    approval_id UUID, 
    side VARCHAR(4) NOT NULL, 
    quantity NUMERIC(20, 6) NOT NULL, 
    est_price NUMERIC(18, 6) NOT NULL, 
    est_value NUMERIC(20, 2) NOT NULL, 
    status VARCHAR(10) NOT NULL, 
    rationale TEXT, 
    request_id VARCHAR(64), 
    created_by UUID, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_orders PRIMARY KEY (id), 
    CONSTRAINT ck_orders_side CHECK (side IN ('BUY', 'SELL')), 
    CONSTRAINT ck_orders_status CHECK (status IN ('draft', 'approved', 'rejected', 'cancelled')), 
    CONSTRAINT ck_orders_amounts CHECK (quantity > 0 AND est_price > 0 AND est_value >= 0), 
    CONSTRAINT fk_orders_approval_id_approvals FOREIGN KEY(approval_id) REFERENCES approvals (id) ON DELETE SET NULL, 
    CONSTRAINT fk_orders_instrument_id_instruments FOREIGN KEY(instrument_id) REFERENCES instruments (id) ON DELETE RESTRICT, 
    CONSTRAINT fk_orders_portfolio_id_portfolios FOREIGN KEY(portfolio_id) REFERENCES portfolios (id) ON DELETE CASCADE
);

CREATE INDEX ix_orders_approval_id ON orders (approval_id);

CREATE INDEX ix_orders_portfolio_status ON orders (portfolio_id, status);

DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN CREATE ROLE anon NOLOGIN; END IF; END $$;

DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN CREATE ROLE authenticated NOLOGIN; END IF; END $$;

DO $$
        DECLARE t record;
        BEGIN
          FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
            EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t.tablename);
            EXECUTE format('REVOKE ALL ON TABLE public.%I FROM anon, authenticated', t.tablename);
          END LOOP;
        END $$;

REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM anon, authenticated;

ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM anon, authenticated;

ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM anon, authenticated;

CREATE OR REPLACE FUNCTION public.audit_logs_append_only() RETURNS trigger
        LANGUAGE plpgsql SET search_path = '' AS $$
        BEGIN
          RAISE EXCEPTION 'audit_logs is append-only';
        END $$;

CREATE TRIGGER audit_logs_no_update_delete BEFORE UPDATE OR DELETE ON public.audit_logs FOR EACH ROW EXECUTE FUNCTION public.audit_logs_append_only();

REVOKE ALL ON FUNCTION public.audit_logs_append_only() FROM PUBLIC;

CREATE TABLE tenants (
    id UUID NOT NULL, 
    slug VARCHAR(42) NOT NULL, 
    name VARCHAR(120) NOT NULL, 
    status VARCHAR(10) NOT NULL, 
    plan VARCHAR(12) NOT NULL, 
    settings JSONB NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    CONSTRAINT pk_tenants PRIMARY KEY (id), 
    CONSTRAINT ck_tenants_slug_format CHECK (slug ~ '^[a-z0-9][a-z0-9-]{1,40}$'), 
    CONSTRAINT ck_tenants_status CHECK (status IN ('active', 'suspended')), 
    CONSTRAINT ck_tenants_plan CHECK (plan IN ('demo', 'standard', 'enterprise')), 
    CONSTRAINT uq_tenants_slug UNIQUE (slug)
);

INSERT INTO tenants (id, slug, name, status, plan, settings) VALUES ('0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01', 'northwind', 'Northwind Asset Management', 'active', 'demo', '{}');

ALTER TABLE a2a_messages ADD COLUMN tenant_id UUID;

UPDATE a2a_messages SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE a2a_messages ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_a2a_messages_tenant_id ON a2a_messages (tenant_id);

ALTER TABLE a2a_messages ADD CONSTRAINT fk_a2a_messages_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE accounts ADD COLUMN tenant_id UUID;

UPDATE accounts SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE accounts ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_accounts_tenant_id ON accounts (tenant_id);

ALTER TABLE accounts ADD CONSTRAINT fk_accounts_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE agent_events ADD COLUMN tenant_id UUID;

UPDATE agent_events SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE agent_events ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_agent_events_tenant_id ON agent_events (tenant_id);

ALTER TABLE agent_events ADD CONSTRAINT fk_agent_events_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE agent_runs ADD COLUMN tenant_id UUID;

UPDATE agent_runs SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE agent_runs ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_agent_runs_tenant_id ON agent_runs (tenant_id);

ALTER TABLE agent_runs ADD CONSTRAINT fk_agent_runs_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE approvals ADD COLUMN tenant_id UUID;

UPDATE approvals SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE approvals ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_approvals_tenant_id ON approvals (tenant_id);

ALTER TABLE approvals ADD CONSTRAINT fk_approvals_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE audit_logs ADD COLUMN tenant_id UUID;

UPDATE audit_logs SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE audit_logs ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_audit_logs_tenant_id ON audit_logs (tenant_id);

ALTER TABLE audit_logs ADD CONSTRAINT fk_audit_logs_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE conversations ADD COLUMN tenant_id UUID;

UPDATE conversations SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE conversations ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_conversations_tenant_id ON conversations (tenant_id);

ALTER TABLE conversations ADD CONSTRAINT fk_conversations_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE customers ADD COLUMN tenant_id UUID;

UPDATE customers SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE customers ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_customers_tenant_id ON customers (tenant_id);

ALTER TABLE customers ADD CONSTRAINT fk_customers_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE document_chunks ADD COLUMN tenant_id UUID;

UPDATE document_chunks SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE document_chunks ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_document_chunks_tenant_id ON document_chunks (tenant_id);

ALTER TABLE document_chunks ADD CONSTRAINT fk_document_chunks_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE documents ADD COLUMN tenant_id UUID;

UPDATE documents SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE documents ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_documents_tenant_id ON documents (tenant_id);

ALTER TABLE documents ADD CONSTRAINT fk_documents_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE fraud_predictions ADD COLUMN tenant_id UUID;

UPDATE fraud_predictions SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE fraud_predictions ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_fraud_predictions_tenant_id ON fraud_predictions (tenant_id);

ALTER TABLE fraud_predictions ADD CONSTRAINT fk_fraud_predictions_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE holdings ADD COLUMN tenant_id UUID;

UPDATE holdings SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE holdings ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_holdings_tenant_id ON holdings (tenant_id);

ALTER TABLE holdings ADD CONSTRAINT fk_holdings_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE mcp_tool_calls ADD COLUMN tenant_id UUID;

UPDATE mcp_tool_calls SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE mcp_tool_calls ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_mcp_tool_calls_tenant_id ON mcp_tool_calls (tenant_id);

ALTER TABLE mcp_tool_calls ADD CONSTRAINT fk_mcp_tool_calls_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE messages ADD COLUMN tenant_id UUID;

UPDATE messages SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE messages ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_messages_tenant_id ON messages (tenant_id);

ALTER TABLE messages ADD CONSTRAINT fk_messages_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE ml_predictions ADD COLUMN tenant_id UUID;

UPDATE ml_predictions SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE ml_predictions ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_ml_predictions_tenant_id ON ml_predictions (tenant_id);

ALTER TABLE ml_predictions ADD CONSTRAINT fk_ml_predictions_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE notification_reads ADD COLUMN tenant_id UUID;

UPDATE notification_reads SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE notification_reads ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_notification_reads_tenant_id ON notification_reads (tenant_id);

ALTER TABLE notification_reads ADD CONSTRAINT fk_notification_reads_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE notifications ADD COLUMN tenant_id UUID;

UPDATE notifications SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE notifications ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_notifications_tenant_id ON notifications (tenant_id);

ALTER TABLE notifications ADD CONSTRAINT fk_notifications_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE orders ADD COLUMN tenant_id UUID;

UPDATE orders SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE orders ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_orders_tenant_id ON orders (tenant_id);

ALTER TABLE orders ADD CONSTRAINT fk_orders_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE portfolios ADD COLUMN tenant_id UUID;

UPDATE portfolios SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE portfolios ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_portfolios_tenant_id ON portfolios (tenant_id);

ALTER TABLE portfolios ADD CONSTRAINT fk_portfolios_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE risk_limits ADD COLUMN tenant_id UUID;

UPDATE risk_limits SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE risk_limits ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_risk_limits_tenant_id ON risk_limits (tenant_id);

ALTER TABLE risk_limits ADD CONSTRAINT fk_risk_limits_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE risk_scores ADD COLUMN tenant_id UUID;

UPDATE risk_scores SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE risk_scores ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_risk_scores_tenant_id ON risk_scores (tenant_id);

ALTER TABLE risk_scores ADD CONSTRAINT fk_risk_scores_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE trades ADD COLUMN tenant_id UUID;

UPDATE trades SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE trades ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_trades_tenant_id ON trades (tenant_id);

ALTER TABLE trades ADD CONSTRAINT fk_trades_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE transactions ADD COLUMN tenant_id UUID;

UPDATE transactions SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE transactions ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_transactions_tenant_id ON transactions (tenant_id);

ALTER TABLE transactions ADD CONSTRAINT fk_transactions_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE users ADD COLUMN tenant_id UUID;

UPDATE users SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE users ALTER COLUMN tenant_id SET NOT NULL;

CREATE INDEX ix_users_tenant_id ON users (tenant_id);

ALTER TABLE users ADD CONSTRAINT fk_users_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE accounts DROP CONSTRAINT uq_accounts_account_number;

ALTER TABLE accounts ADD CONSTRAINT uq_accounts_tenant_id_account_number UNIQUE (tenant_id, account_number);

ALTER TABLE approvals DROP CONSTRAINT uq_approvals_idempotency_key;

ALTER TABLE approvals ADD CONSTRAINT uq_approvals_tenant_id_idempotency_key UNIQUE (tenant_id, idempotency_key);

ALTER TABLE customers DROP CONSTRAINT uq_customers_customer_code;

ALTER TABLE customers ADD CONSTRAINT uq_customers_tenant_id_customer_code UNIQUE (tenant_id, customer_code);

ALTER TABLE documents DROP CONSTRAINT uq_documents_source;

ALTER TABLE documents ADD CONSTRAINT uq_documents_tenant_id_source UNIQUE (tenant_id, source);

ALTER TABLE portfolios DROP CONSTRAINT uq_portfolios_code;

ALTER TABLE portfolios ADD CONSTRAINT uq_portfolios_tenant_id_code UNIQUE (tenant_id, code);

ALTER TABLE transactions DROP CONSTRAINT uq_transactions_transaction_ref;

ALTER TABLE transactions ADD CONSTRAINT uq_transactions_tenant_id_transaction_ref UNIQUE (tenant_id, transaction_ref);

ALTER TABLE risk_limits DROP CONSTRAINT uq_risk_limits_portfolio_id_limit_type_scope;

ALTER TABLE risk_limits ADD CONSTRAINT uq_risk_limits_tenant_id_portfolio_id_limit_type_scope UNIQUE (tenant_id, portfolio_id, limit_type, scope);

ALTER TABLE kb_state ADD COLUMN tenant_id UUID;

UPDATE kb_state SET tenant_id = '0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01';

ALTER TABLE kb_state DROP CONSTRAINT ck_kb_state_singleton;

ALTER TABLE kb_state DROP CONSTRAINT pk_kb_state;

ALTER TABLE kb_state DROP COLUMN id;

ALTER TABLE kb_state ALTER COLUMN tenant_id SET NOT NULL;

ALTER TABLE kb_state ADD CONSTRAINT pk_kb_state PRIMARY KEY (tenant_id);

ALTER TABLE kb_state ADD CONSTRAINT fk_kb_state_tenant_id_tenants FOREIGN KEY(tenant_id) REFERENCES tenants (id) ON DELETE CASCADE;

ALTER TABLE public.tenants ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.tenants FROM anon, authenticated;

CREATE POLICY tenant_isolation ON public.a2a_messages FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.accounts FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.agent_events FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.agent_runs FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.approvals FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.audit_logs FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.conversations FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.customers FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.document_chunks FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.documents FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.fraud_predictions FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.holdings FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.mcp_tool_calls FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.messages FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.ml_predictions FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.notification_reads FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.notifications FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.orders FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.portfolios FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.risk_limits FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.risk_scores FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.trades FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.transactions FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.users FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE POLICY tenant_isolation ON public.kb_state FOR ALL USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid)) WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, ((NULLIF(current_setting('request.jwt.claims', true), '')::jsonb -> 'app_metadata' ->> 'tenant_id'))::uuid));

CREATE TABLE IF NOT EXISTS checkpoint_migrations (
    v INTEGER PRIMARY KEY
);;

INSERT INTO checkpoint_migrations (v) VALUES (0) ON CONFLICT (v) DO NOTHING;

CREATE TABLE IF NOT EXISTS checkpoints (
    thread_id TEXT NOT NULL,
    checkpoint_ns TEXT NOT NULL DEFAULT '',
    checkpoint_id TEXT NOT NULL,
    parent_checkpoint_id TEXT,
    type TEXT,
    checkpoint JSONB NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}',
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
);;

INSERT INTO checkpoint_migrations (v) VALUES (1) ON CONFLICT (v) DO NOTHING;

CREATE TABLE IF NOT EXISTS checkpoint_blobs (
    thread_id TEXT NOT NULL,
    checkpoint_ns TEXT NOT NULL DEFAULT '',
    channel TEXT NOT NULL,
    version TEXT NOT NULL,
    type TEXT NOT NULL,
    blob BYTEA,
    PRIMARY KEY (thread_id, checkpoint_ns, channel, version)
);;

INSERT INTO checkpoint_migrations (v) VALUES (2) ON CONFLICT (v) DO NOTHING;

CREATE TABLE IF NOT EXISTS checkpoint_writes (
    thread_id TEXT NOT NULL,
    checkpoint_ns TEXT NOT NULL DEFAULT '',
    checkpoint_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    channel TEXT NOT NULL,
    type TEXT,
    blob BYTEA NOT NULL,
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
);;

INSERT INTO checkpoint_migrations (v) VALUES (3) ON CONFLICT (v) DO NOTHING;

ALTER TABLE checkpoint_blobs ALTER COLUMN blob DROP not null;;

INSERT INTO checkpoint_migrations (v) VALUES (4) ON CONFLICT (v) DO NOTHING;

SELECT 1;;

INSERT INTO checkpoint_migrations (v) VALUES (5) ON CONFLICT (v) DO NOTHING;

CREATE INDEX IF NOT EXISTS checkpoints_thread_id_idx ON checkpoints(thread_id);;

INSERT INTO checkpoint_migrations (v) VALUES (6) ON CONFLICT (v) DO NOTHING;

CREATE INDEX IF NOT EXISTS checkpoint_blobs_thread_id_idx ON checkpoint_blobs(thread_id);;

INSERT INTO checkpoint_migrations (v) VALUES (7) ON CONFLICT (v) DO NOTHING;

CREATE INDEX IF NOT EXISTS checkpoint_writes_thread_id_idx ON checkpoint_writes(thread_id);;

INSERT INTO checkpoint_migrations (v) VALUES (8) ON CONFLICT (v) DO NOTHING;

ALTER TABLE checkpoint_writes ADD COLUMN IF NOT EXISTS task_path TEXT NOT NULL DEFAULT '';;

INSERT INTO checkpoint_migrations (v) VALUES (9) ON CONFLICT (v) DO NOTHING;

ALTER TABLE checkpoint_migrations ENABLE ROW LEVEL SECURITY;

ALTER TABLE checkpoints ENABLE ROW LEVEL SECURITY;

ALTER TABLE checkpoint_blobs ENABLE ROW LEVEL SECURITY;

ALTER TABLE checkpoint_writes ENABLE ROW LEVEL SECURITY;
