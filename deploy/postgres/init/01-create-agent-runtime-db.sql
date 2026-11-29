-- 首次初始化数据卷时，除 POSTGRES_DB 指定的主库外，再建出Agent Runtime用的库
CREATE DATABASE agent_hub_agent_runtime;
