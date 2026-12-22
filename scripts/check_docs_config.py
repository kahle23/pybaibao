"""baibao 文档示例实跑的项目配置。

docs 示例里这些调用不能在检查机器上实跑：要真实外部服务、要本机配置文件，
或者会永久改动机器。命中的示例块按"跳过"处理，需对照测试人工核对。
"""

# 示例里不实跑的调用：(正则, 原因)
NEVER_RUN = [
    # 永久写本机（Windows 注册表 / Unix shell 配置文件、PATH）
    (r"\.set_var\(|\.append_to_path\(|\.remove_from_path\(", "永久写本机环境变量"),
    # 要真实数据库（MySQL/PostgreSQL 客户端构造即建连接池）
    (r"\bMysqlClient\(|\bPostgresqlClient\(", "要真实 MySQL/PostgreSQL 连接"),
    # SQL 执行类示例挂在已注册实例上，没库跑不了
    (r"\.execute\(|\.query\(", "SQL 示例要真实数据库"),
    # 邮件发送要真实 SMTP 服务与凭证
    (r"\.send\(|\bEmailClient\(|send_text\(|send_html\(", "要真实 SMTP 服务"),
    (r"email_config\.json", "要本机邮件配置文件"),
    # 对象存储示例要 .baibao/oss.config 或真实云端凭证
    (r"\boss_mgr\.|\bAliyunOssClient\(", "要 oss.config 配置或真实云端"),
    # work 事项要已配置的 rdb 实例
    (r"\bMySqlWorkItemService\(", "要已配置的 rdb 实例"),
    # PDF 示例按连续教程写（doc/part/annotator 跨块传递），且要真实 PDF 文件
    (r"baibao\.office\.pdf", "PDF 示例要真实 PDF 文件，且按上文状态续写"),
    (r"\bannotator\.|\bplacer\.", "PDF 示例按上文状态续写"),
    # OCR 的 easy/paddle 引擎要装重依赖并下载模型；统一工厂会触发自动安装
    (r"\bPaddleOcr|\bEasyOcr\(|build_ocr_engine\(", "要装 OCR 重依赖或下载模型"),
    # LLM 对话要真实服务与密钥
    (r"\bchat\(|\bstream_chat\(", "要真实 LLM 服务与密钥"),
    # 网站完整检测要真实网络与目标站点
    (r"\bcheck_website\(|\bWebCheckOptions\(", "完整检测要真实网络"),
]
