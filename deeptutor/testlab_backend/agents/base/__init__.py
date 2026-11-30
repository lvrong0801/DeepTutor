"""Agent 共享底座

参考 deepseek-harness "一切皆插件" 与 hermes-agent "持久记忆+自改进技能" 的思路,
仅保留 DSH 各 agent 共用的提示、记忆、上下文和追踪组件;
旧 DeepAgents filesystem/shell backend 已移除。

- console:    fix_console_encoding(win32 GBK 控制台兼容)
- middleware: ContextInjectionMiddleware(参数化上下文注入) / ToolLoopGuardMiddleware(同参重复调用拦截)
- memory:     memory_sources(跨会话 AGENTS.md 种子,文件已存在则不覆盖)
- tracing:    setup_mlflow_tracing(MLflow 8100 探测+初始化,2s 速败跳过)
"""


def setup_mlflow_tracing(experiment_name: str, prefix: str) -> None:
    """MLflow tracing 初始化(8100 评测平台),服务不可达时 2s TCP 预检直接跳过。

    旧实现在各 agent 里直接 mlflow.set_experiment:8100 宕机时 urllib3 指数退避逐个
    agent 串行重试,uvicorn 绑定被卡 10 分钟+(2026-10-30 实案)。先探测端口再初始化。
    关停: 环境变量 WEB_AGENT_MLFLOW_TRACING=0;换实验: MLFLOW_EXPERIMENT_NAME=xxx
    (实验名为各 agent 共享进程的全局配置,后加载的图覆盖先加载的,属已知行为)。
    """
    import logging
    import os
    import socket
    from urllib.parse import urlparse

    if os.getenv("WEB_AGENT_MLFLOW_TRACING", "1") == "0":
        return
    logger = logging.getLogger(prefix)
    uri = os.getenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:8100/mlflow")
    parts = urlparse(uri)
    try:
        with socket.create_connection((parts.hostname, parts.port or 80), timeout=2):
            pass
    except OSError:
        logger.warning("%s MLflow tracing 跳过(%s 不可达)", prefix, uri)
        return
    try:
        import mlflow

        mlflow.set_tracking_uri(uri)
        mlflow.set_experiment(os.getenv("MLFLOW_EXPERIMENT_NAME", experiment_name))
        mlflow.langchain.autolog()
    except Exception as e:  # noqa: BLE001
        logger.warning("%s MLflow tracing disabled: %s", prefix, e)
