# SDMS 接口规则配置与测试

[规则配置](http://127.0.0.1:3001/?page=tagConfig) · [执行测试](http://127.0.0.1:3001/?page=tagTest)

## 快速演示

选择「载入示例」。示例仅验证接口组合，表达式为「发热等级包含发热一级 AND（首次就诊 OR 疼痛患者）」，不代表临床建议。点击「＋ 子组」可嵌套 AND 或 OR。选中类别后仅显示本级和子级条件。打开画布可点击节点继续编辑。

填写编码、名称、操作人和命中提示，编译并保存。已保存规则按版本号执行。配置页左侧规则列表展示每条规则的最新版本，可搜索、点击载入；卡片上的「删除」经二次确认后移除该规则及其全部历史版本（`DELETE /api/knowledge/tag-rules/rules/{seq}`，仅允许删除最新版本，版本已变更时返回 409），删除后编码可重新使用。执行测试页默认进入「患者 ID 查询」。输入授权编号后按回车或点击「查询患者标签并执行规则」。可展开首屏请求体，查询失败时不会执行规则或复用上次结果。

如需测试示例，切换到「模拟填值」，选中版本，填入正向值后执行，应命中。将发热等级改成仅发热二级，预期未命中。清空输入后执行，预期资料不足。命中提示只展示，不触发外部业务操作。

## 服务配置

服务端从 SDMS_API_KEY 或 SDMS_API_KEY_FILE 读取裸密钥，统一添加 Authorization 的 ApiKey 前缀和 x-zoe-inst-code 的 H5 标识。禁止把密钥写入前端或提交到仓库。SDMS_DICT_DIR 可指定仅服务用户可读写的字典快照目录。接口为内网 HTTP，限受信网络使用。仅供本地沙箱，接入业务系统前应配置访问控制和传输保护。

配置端依次使用 getTagClassDictTree、getTagList、getTagDetail。分类从 tagClassId 和 parentTagClassId 建树，用 tagClassCode 关联。列表使用 page.pageNumber 和 page.pageSize 分页，明细传 tagId。条件值来自 tagValueInfoList。缺少值域时只允许「已返回结果」，不推断阴性或阳性。接口错误时配置页可使用本地快照并显示提示。刷新字典不会改写已保存版本。

执行端在 patient 模式才调用 getPatientTagResultInfo，POST 提交 patientId、空字符串 patientName、tagValueCode、tagValueName、tagName、keyWord、空数组 tagId 及 page（从第 1 页开始，每页 10 条）。实测非空记录使用 objectId 对应 patientId，逐条核对身份，排除 deleteFlag 或 businessExpireFlag 标为真的记录，按 tagId 或唯一 tagCode 对应条件，按 tagValueId、tagValueCode 或 tagValueName 对应选项。businessValue 不作为枚举值或阳性标识，未维护值域的条件只判断是否有有效记录。多值按集合包含关系判断，缺失条件不能推断为「不包含」。传给 Drools 的是各选项是否出现的布尔事实和嵌套条件树。规则版本只存条件、字典快照和操作人，不保存患者结果。

## 调用示例

从 GET /api/knowledge/tag-rules/rules 取 seq 作为版本号。对 POST /api/knowledge/tag-rules/execute 使用 application/json。以下示例中的 1 应替换为实际 seq。长编号使用字符串防止精度丢失。

模拟填值，条件项 ID 对应多个值 ID。

```json
{"seq":1,"mode":"manual","values":{"450166105098141696":["453404333245509632"]}}
```

直传脱敏结果。

```json
{"seq":1,"mode":"payload","records":[{"tagId":"450166105098141696","tagValueCode":"FIRST_VISIT"}]}
```

执行时查询测试编号。

```json
{"seq":1,"mode":"patient","patientId":"SYNTHETIC-NONEXISTENT-TEST"}
```

返回 status、trace、branches、action、drl。上游请求失败、身份不符或未知字典值会报错，不自动切换为模拟数据。
