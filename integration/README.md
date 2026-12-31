# 临床规则工作台

来源为 [qiubin/ai-rule-engine main](https://github.com/qiubin/ai-rule-engine/tree/43a004ed397fc6ed5f33a0c74f70463c6d5216d8)。HCM 使用上游 RuleExecutor，条件组使用 DrlCompiler 与 RuleExecutor。Spring 管理服务与业务 MySQL 未启动。当前集成使用 FastAPI 管理、SQLite 存储与本地 Java 进程执行。

## 本机启动

在项目根目录分别开三个终端，使用 JDK 8、Maven 3.9、已安装依赖的 backend/.venv 及 frontend。首次运行 Maven 需要下载依赖，已有缓存时可以加 -o。请传入已有演示库副本的绝对路径，避免在业务库演示。

```sh
bash integration/start-clinical.sh
```

```sh
cd backend
SQLITE_PATH=/tmp/hcm-live-5183/demo.db PARSER_WARMUP_ENABLED=false .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 5183
```

```sh
cd frontend
node_modules/.bin/vite --host 127.0.0.1 --port 5185 --strictPort
```

[病历试算](http://127.0.0.1:5185/hcm-demo.html) · [原有审核台](http://127.0.0.1:5185/rules/hcm-golden)

- 选择 G02，点击待补项回到录入框。选择 G10，查看评分。选择 G12，展开指南原文对照。
- 载入冲突示例，点击两个原句检查对应位置。试算时冲突字段暂不传给引擎。人工输入署名及理由后确认。复核日志保存文书摘要、位置、候选值、模板版本及更正，不保留整份文书。仅限合成数据，请勿在理由中填写患者身份信息。
- 在事实与复核页新增 ext_ 开头的跨病种字段。数值字段需填写单位。布尔字段可以设置召回词及章节。非结构化自动提取只提供待核候选，其他字段支持手工录入。
- 选择 G12 后进入规则编写，选 G12 作为指南依据，点击原文提取条件，检查条件、画布 JSON 及实际 DRL。该方式只抽取句内条件。需人工核对适用人群、豁免和时间范围。模型按钮使用系统配置中已启动的本机模型，禁止外发病历，模型建议不得自动发布。
- 填写病种包、编码、动作对象、方向、证据和编写人。保存后由另一个署名复核启用，回到病历底部勾选。两个包命中同一对象且方向相反时会提示冲突。撤回后可载入历史版本另存为草稿再审核。
- 正式接口仅运行已审核且发布验证通过的 HCM 版本。文件摘要变更后需重启两个后端、重新审核和发布。自定义规则只能在沙箱试算，避免混入正式结果。

## 自动化检查

```sh
backend/.venv/bin/python integration/verify_clinical.py
backend/.venv/bin/python integration/check_lab.py
(cd backend && .venv/bin/python -m pytest -q -rs)
(cd frontend && npm test && npm run build)
(cd ai-rule-engine/rule-engine-server && mvn -o test)
backend/.venv/bin/python backend/scripts/audit_hcm_evidence.py --database /tmp/hcm-live-5183/demo.db
```

前两项需要运行中的 5187 服务。旧的 G01.java、G01.drl、check_g01.py 和 start-drools.sh 仅保留首次对照历史，已停用 5184 和 5186。Python 判定函数供对照基线使用。正式路径没有引擎失败时的静默回退。

## 工程限制

Java 服务只监听本机 5187。启动器读取 Maven testPath，容器镜像仅包含规则源用于校验，未编排 JVM。每个进程最多缓存 128 份不同条件图，达到上限需重启。使用条件编译白名单，禁止上传任意脚本。自定义包仅支持单组 AND 或 OR、比较运算与声明式动作，不能用编辑器无损反向编辑手写 HCM DRL。当前沙箱使用署名区分编写和审核人员，未接入身份认证。上线前还需进行访问控制、回放验证、容量测试及医学审批。

[测试与审核报告](../docs/HCM-Drools-audit.md) · [逐条件证据清单](../docs/HCM-Drools-claims.md)
