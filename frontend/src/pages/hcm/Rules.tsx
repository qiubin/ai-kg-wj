import { useSearchParams } from 'react-router-dom';
import { useState } from 'react';
import { Button, Empty, Form, Input, Radio, Select, Space, Tag, message } from 'antd';
import { failure, request, type Context, type Draft } from './client';
import { Start } from './Lab';

const required = [{ required: true, message: '请填写此项' }];
const initial = { op: '=', unit: '' };

export function Rules({ ws, topic, go, refresh }: Context) {
  const sources = ws.statements.filter((s) => s.topic === topic.id && s.accepted);
  const [busy, setBusy] = useState(false);
  const drafts = ws.drafts.filter((s) => s.topic === topic.id);
  const [id, setId] = useState('');
  const [params] = useSearchParams();
  const example = drafts.find(
    (d) => d.id === params.get('example') && d.ready && d.category === params.get('category'),
  );
  const category =
    example?.category ||
    ws.rules.find((r) => r[0] === params.get('category') && r[2] === topic.id)?.[0] ||
    ws.rules.find((r) => r[2] === topic.id)?.[0];
  const draft = drafts.find((x) => x.id === id) || example || drafts[0];
  const name = (d: Draft) => ws.rules.find((r) => r[0] === d.category)?.[1] + ' · ' + d.action;
  return (
    <div className="lab-grid">
      <section>
        <h2>规则模板 · 12 类</h2>
        <a href="/rules/hcm-templates">查看 10 类扩展模板与实例</a>
        {example && (
          <p>
            <Tag color="orange">预研数据</Tag>已套用「{example.scenario}」。保存将创建新草案，不覆盖原实例。
          </p>
        )}
        <p>
          选择模板可跳到建议的知识问题。各类别共用条件编辑器，仅支持数值比较与文本匹配，不能替代风险公式或临床规则引擎。
        </p>
        <Space wrap size={6}>
          {ws.rules.map(([key, label, t]) => (
            <Button
              key={key}
              type={category === key ? 'primary' : 'default'}
              onClick={() => {
                go('rules', t, key);
              }}
            >
              {label}
            </Button>
          ))}
        </Space>
        <div className="lab-level" />
        {!sources.length ? (
          <Start text="请先摘录并采纳一条原文陈述" click={() => go('sources')} />
        ) : (
          <Form
            layout="vertical"
            key={example?.id || topic.id + category}
            initialValues={{
              statement: example?.statement || sources[0].id,
              category,
              conditions: example?.conditions || [initial],
              mode: example?.mode || 'all',
              action: example?.action,
            }}
            onFinish={async (v) => {
              setBusy(true);
              try {
                const d = await request<Draft>(
                  example ? '/profiles/' + example.category + '/drafts' : '/drafts',
                  v,
                );
                await refresh();
                setId(d.id);
                message.success('已保存预研草案');
              } catch (e) {
                failure(e);
              } finally {
                setBusy(false);
              }
            }}
          >
            <Form.Item label="规则类型" name="category" rules={required}>
              <Select disabled={!!example} options={ws.rules.map(([value, label]) => ({ value, label }))} />
            </Form.Item>
            <Form.Item label="采纳依据 · 继承人群与场景" name="statement" rules={required}>
              <Select
                options={sources.map((s) => ({
                  value: s.id,
                  label: s.population + ' / ' + s.scenario + ' · ' + s.claim,
                }))}
              />
            </Form.Item>
            <Form.Item name="mode">
              <Radio.Group
                options={[
                  { value: 'all', label: '全部满足' },
                  { value: 'any', label: '任一满足', disabled: !!example },
                ]}
              />
            </Form.Item>
            <Form.List name="conditions">
              {(fields, { add, remove }) => (
                <>
                  {fields.map((f) => (
                    <div className="lab-cond" key={f.key}>
                      <Form.Item name={[f.name, 'field']} rules={required}>
                        <Input placeholder="指标" />
                      </Form.Item>
                      <Form.Item name={[f.name, 'op']}>
                        <Select options={['=', '>=', '>', '<=', '<'].map((value) => ({ value }))} />
                      </Form.Item>
                      <Form.Item name={[f.name, 'value']} rules={required}>
                        <Input placeholder="目标值" />
                      </Form.Item>
                      <Form.Item name={[f.name, 'unit']}>
                        <Input placeholder="单位" />
                      </Form.Item>
                      <Button disabled={fields.length === 1} onClick={() => remove(f.name)}>
                        移除
                      </Button>
                    </div>
                  ))}
                  <Button type="dashed" disabled={fields.length >= 8} onClick={() => add(initial)}>
                    ＋ 增加条件
                  </Button>
                </>
              )}
            </Form.List>
            <Form.Item label="命中时展示的预研提示" name="action" rules={required}>
              <Input.TextArea maxLength={300} />
            </Form.Item>
            <Button type="primary" htmlType="submit" loading={busy}>
              生成并保存草案
            </Button>
          </Form>
        )}
      </section>
      <section>
        <div className="lab-row">
          <h2>合成病例试算</h2>
          <Button onClick={() => go('fusion')}>回看依据</Button>
        </div>
        <p>仅输入模拟数值。任一字段缺失、单位不符或数值无效时暂停判定。</p>
        {!draft ? (
          <Empty description="本问题尚无草案" />
        ) : (
          <>
            <Select
              style={{ width: '100%' }}
              value={draft.id}
              onChange={setId}
              options={drafts.map((d) => ({ value: d.id, label: name(d) }))}
            />
            <p>{ws.statements.find((s) => s.id === draft.statement)?.title}</p>
            {!draft.ready ? (
              <Tag color="orange">证据已变更，需复核并重建</Tag>
            ) : (
              <Trial draft={draft} key={draft.id} refresh={refresh} />
            )}
          </>
        )}
      </section>
    </div>
  );
}
function Trial({ draft: d, refresh }: { draft: Draft; refresh: Context['refresh'] }) {
  const [result, show] = useState<{ result: string; details: string[] }>();
  const fields = [...new Set(d.conditions.map((c) => c.field))];
  return (
    <Form
      layout="vertical"
      initialValues={{
        population: d.population,
        scenario: d.scenario,
        values: fields.map((f) => ({ unit: d.conditions.find((c) => c.field === f)?.unit })),
      }}
      onValuesChange={() => show(undefined)}
      onFinish={async (v) => {
        try {
          show(
            await request('/drafts/' + d.id + '/simulate', {
              population: v.population,
              scenario: v.scenario,
              inputs: Object.fromEntries(fields.map((f, i) => [f, v.values[i] || {}])),
            }),
          );
          await refresh();
        } catch (e) {
          failure(e);
        }
      }}
    >
      <div className="lab-row">
        <Form.Item label="模拟人群" name="population">
          <Input />
        </Form.Item>
        <Form.Item label="模拟场景" name="scenario">
          <Input />
        </Form.Item>
      </div>
      {fields.map((f, i) => (
        <Space key={f}>
          <Form.Item label={f} name={['values', i, 'value']}>
            <Input placeholder="留空模拟缺失" />
          </Form.Item>
          <Form.Item label="单位" name={['values', i, 'unit']}>
            <Input />
          </Form.Item>
        </Space>
      ))}
      <div>
        <Button type="primary" htmlType="submit">
          运行本地试算
        </Button>
      </div>
      <p>累计试算 {d.trials?.length || 0} 次，留存结果与判定轨迹，不保存病例输入。</p>
      <h3>
        {d.mode === 'all' ? '全部满足' : '任一满足'}　{result && <Tag color="blue">{result.result}</Tag>}
      </h3>
      {d.conditions.map((c, i) => (
        <p key={i}>
          {c.field} {c.op} {c.value} {c.unit}　{result?.details[i]}
        </p>
      ))}
      {result?.result === '命中' && <div className="lab-quote">{d.action}</div>}
    </Form>
  );
}
