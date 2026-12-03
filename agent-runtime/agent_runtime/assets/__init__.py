"""可信图片资产：签名 URL 与内容嗅探。

本包不依赖框架配置；签名密钥由调用方传入，Settings 从环境变量读取后
使用 :func:`agent_runtime.assets.signing.derive_signing_key` 回退派生。
"""
