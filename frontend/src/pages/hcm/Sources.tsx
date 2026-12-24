import { useState } from 'react';
import {
  Alert,
  Button,
  Checkbox,
  Collapse,
  Drawer,
  Empty,
  Form,
  Input,
  Radio,
  Select,
  Space,
  Tag,
  message,
} from 'antd';
import { Link } from 'react-router-dom';
import {
  failure,
  request,
  shortTime,
  type Context,
  type Paper,
  type Passage,
  type Statement,
} from './client';
import { Start } from './Lab';

type Search = { warnings: string[]; query: string; results: Paper[] };
const required = [{ required: true, message: '请填写此项' }];

export function Sources({ topic, ws, refresh, go }: Context) {
  const [docs, setDocs] = useState(
    ws.documents
      .filter((d) => /肥厚[型性]心肌病|HCM/i.test(d.title))
      .map((d) => d.id)
      .slice(0, 30),
  );
  const [rows, setRows] = useState<Passage[]>();
  const [pick, setPick] = useState<Passage>();
  const [busy, setBusy] = useState('');
  const [provider, setProvider] = useState('both');
  const [expand, setExpand] = useState(false);
  const [search, setSearch] = useState<Search>();
  const papers = ws.papers.filter((p) => p.topic === topic.id);
  const base = '/topics/' + topic.id;
  async function run(key: string, fn: () => Promise<void>) {
    setBusy(key);
    try {
      await fn();
    } catch (e) {
      failure(e);
    } finally {
      setBusy('');
    }
  }
  function paper(p: Paper) {
    const pinned = papers.some((x) => x.url === p.url || (p.doi && x.doi === p.doi));
    return (
      <div key={p.url} className="lab-paper">
        <a href={p.url} rel="noreferrer" target="_blank">
          {p.title}
        </a>
        <div className="lab-row">
          <p>
            {p.provider} · {p.year || '年份待核'}
          </p>
          {pinned ? (
            <Tag>已登记</Tag>
          ) : (
            <Button
              size="small"
              disabled={!!busy}
              onClick={() =>
                run('pin', async () => {
                  await request(base + '/papers', { ...p, query: search?.query });
                  await refresh();
                })
              }
            >
              登记线索
            </Button>
          )}
        </div>
      </div>
    );
  }
  return (
    <>
      <div className="lab-grid">
        <section>
          <div className="lab-row">
            <h2>本地原文</h2>
            <Link to="/documents">上传与解析文档 ↗</Link>
          </div>
          <p>从已解析文档中按关键词筛选，每份最多展示 8 段。相同篇名请按文档编号选择版本。</p>
          <Select
            mode="multiple"
            maxTagCount={2}
            maxCount={30}
            style={{ width: '100%' }}
            value={docs}
            onChange={(x) => {
              setDocs(x);
              setRows(undefined);
            }}
            optionFilterProp="label"
            options={ws.documents.map((d) => ({
              label: d.title + ' · ' + d.id.slice(-5) + ' / ' + d.chunks + ' 段',
              value: d.id,
            }))}
          />
          <div className="lab-actions">
            <Button
              type="primary"
              disabled={!docs.length || !!busy}
              loading={busy === 'local'}
              onClick={() =>
                run('local', async () => setRows(await request(base + '/local', { documents: docs })))
              }
            >
              分文档提取候选
            </Button>
            <Button onClick={() => go('fusion')}>查看已摘录陈述</Button>
          </div>
          {!rows ? (
            <p>检索词　{topic.terms.join(' / ')}</p>
          ) : !rows.length ? (
            <Empty description="未匹配原文，请调整关键词或补充文献" />
          ) : (
            <Collapse
              defaultActiveKey={[rows[0].doc_id]}
              items={docs.flatMap((id) => {
                const data = rows.filter((r) => r.doc_id === id);
                return data.length
                  ? [
                      {
                        key: id,
                        label: data[0].title + ' · ' + id.slice(-5) + '（' + data.length + '）',
                        children: data.map((r) => (
                          <div className="lab-paper" key={r.id}>
                            <div className="lab-row">
                              <span>{r.page_no ? '第 ' + r.page_no + ' 页' : r.section_title || '正文'}</span>
                              <Button size="small" onClick={() => setPick(r)}>
                                摘录陈述
                              </Button>
                            </div>
                            <p>{r.terms.join(' · ')}</p>
                            <div className="lab-quote">{r.quote}</div>
                          </div>
                        )),
                      },
                    ]
                  : [];
              })}
            />
          )}
        </section>
        <section>
          <h2>联网补充来源</h2>
          <p>只检索公开病种词。题录仅供查找原文，不计入证据覆盖率。</p>
          <Radio.Group
            optionType="button"
            value={provider}
            onChange={(e) => setProvider(e.target.value)}
            options={[{ value: 'both', label: '双源检索' }, 'Europe PMC', 'Crossref']}
          />
          <p>hypertrophic cardiomyopathy · {topic.search}</p>
          <Checkbox checked={expand} onChange={(e) => setExpand(e.target.checked)}>
            用已配置模型扩展公开检索词
          </Checkbox>
          <div className="lab-actions">
            <Button
              type="primary"
              disabled={!!busy}
              loading={busy === 'search'}
              onClick={() =>
                run('search', async () => {
                  setSearch(undefined);
                  setSearch(await request(base + '/search', { expand, provider }));
                })
              }
            >
              联网检索
            </Button>
            <Link to="/settings/config?tab=model">模型配置 ↗</Link>
          </div>
          <Collapse
            items={[
              {
                key: 'saved',
                label: '已登记线索 · ' + papers.length,
                children: papers.length ? papers.map(paper) : '尚无线索',
              },
            ]}
          />
          {search && (
            <>
              <p>
                {search.query} · {search.results.length} 条结果
              </p>
              {search.warnings.map((w) => (
                <Alert key={w} title={w} type="warning" />
              ))}
              {search.results.map(paper)}
            </>
          )}
        </section>
      </div>
      <Drawer
        width={560}
        open={!!pick}
        title="技术预研 · 从原文生成陈述"
        onClose={() => setPick(undefined)}
        destroyOnHidden
      >
        {pick && (
          <Form
            key={pick.id}
            layout="vertical"
            initialValues={{ quote: pick.quote, attributes: {} }}
            onFinish={(v) =>
              run('capture', async () => {
                await request(base + '/statements', { ...v, chunk: pick.id });
                await refresh();
                setPick(undefined);
                message.success('陈述已进入融合待审列表');
              })
            }
          >
            <h3>{pick.title}</h3>
            <p>{topic.question}</p>
            {!!papers.length && (
              <Form.Item label="关联联网题录 · 核实与原文一致后选择" name="paper">
                <Select allowClear options={papers.map((p) => ({ value: p.id, label: p.title }))} />
              </Form.Item>
            )}
            <Form.Item label="原文引句 · 可截短，保留至少 6 个连续字符" name="quote" rules={required}>
              <Input.TextArea rows={6} maxLength={600} />
            </Form.Item>
            <Form.Item label="提炼为一条独立陈述" name="claim" rules={required}>
              <Input.TextArea rows={3} maxLength={400} />
            </Form.Item>
            <Form.Item label="适用人群" name="population" rules={required}>
              <Input placeholder="按原文填写，例如成人" maxLength={80} />
            </Form.Item>
            <Form.Item label="临床场景" name="scenario" rules={required}>
              <Input placeholder="例如检查期间，避免与常规治疗混用" maxLength={120} />
            </Form.Item>
            <Form.Item label="推荐等级 / 证据等级" name="grade">
              <Input placeholder="原文未给出时留空" maxLength={40} />
            </Form.Item>
            <Collapse
              items={[
                {
                  key: 'fields',
                  label: '补充模板字段',
                  children: topic.fields
                    .filter((f) => !['来源版本', '原文位置', '人群', '临床场景', '推荐等级'].includes(f))
                    .map((f) => (
                      <Form.Item name={['attributes', f]} key={f} label={f}>
                        <Input maxLength={300} />
                      </Form.Item>
                    )),
                },
              ]}
            />
            <div className="lab-actions">
              <Button type="primary" htmlType="submit" loading={busy === 'capture'}>
                核对原文并保存待审陈述
              </Button>
            </div>
          </Form>
        )}
      </Drawer>
    </>
  );
}

export function Fusion({ ws, topic, go, refresh }: Context) {
  const list = ws.statements.filter((s) => s.topic === topic.id);
  const [selected, setSelected] = useState<Statement>();
  const [busy, setBusy] = useState(false);
  const groups = Array.from(
    new Set(list.map((s) => JSON.stringify([s.population.toLowerCase(), s.scenario.toLowerCase()]))),
  );
  return (
    <section>
      <div className="lab-row">
        <h2>多指南对照 · {list.length} 条</h2>
        <Space wrap>
          <Button onClick={() => go('sources')}>追加来源</Button>
          <Button type="primary" onClick={() => go('rules')}>
            规则试算
          </Button>
        </Space>
      </div>
      <p>
        按问题、人群和场景分组。不同陈述有待审项时暂停整组采纳。请人工判断一致、互补或冲突，逐项留存裁决理由。
      </p>
      {!list.length && <Start text="本问题尚无原文陈述" click={() => go('sources')} />}
      {groups.map((k) => {
        const group = list.filter(
          (s) => JSON.stringify([s.population.toLowerCase(), s.scenario.toLowerCase()]) === k,
        );
        return (
          <div key={k} className="lab-level">
            <h3>
              {group[0].population}　/　{group[0].scenario}　
              {group.some((s) => s.blocked) && <Tag color="orange">待裁决</Tag>}
            </h3>
            <div className="lab-compare">
              {group.map((s) => (
                <article key={s.id}>
                  <div className="lab-row">
                    <Tag color={s.accepted ? 'green' : 'default'}>
                      {s.stale ? '旧模板 · 需重新摘录' : s.verdict}
                    </Tag>
                    <Button size="small" disabled={s.stale} onClick={() => setSelected(s)}>
                      审核与裁决
                    </Button>
                  </div>
                  <h3>{s.claim}</h3>
                  <p>
                    {s.title} · {s.page ? '第 ' + s.page + ' 页' : s.section || '正文'} ·{' '}
                    {s.grade || '等级未记录'}
                  </p>
                  <div className="lab-quote">{s.quote}</div>
                  <p>
                    {s.entity} · {s.question}
                  </p>
                  {Object.entries(s.attributes).map(([k, v]) =>
                    v ? (
                      <div key={k}>
                        {k}　{v}
                      </div>
                    ) : null,
                  )}
                  {s.history.map((h, i) => (
                    <p key={i}>
                      {shortTime(h.time)}　{h.reviewer} · {h.verdict} · {h.note}
                    </p>
                  ))}
                </article>
              ))}
            </div>
          </div>
        );
      })}
      <Drawer
        open={!!selected}
        onClose={() => setSelected(undefined)}
        title="预研裁决 · 不代表临床审核"
        destroyOnHidden
      >
        {selected && (
          <Form
            layout="vertical"
            onFinish={async (v) => {
              setBusy(true);
              try {
                await request('/review/' + selected.id, v);
                await refresh();
                setSelected(undefined);
              } catch (e) {
                failure(e);
              } finally {
                setBusy(false);
              }
            }}
          >
            <h3>{selected.claim}</h3>
            <p>{selected.quote}</p>
            <Form.Item label="裁决" name="verdict" rules={required}>
              <Select
                options={['采纳', '一致', '互补', '差异待裁决', '不采纳', '被替代'].map((value) => ({
                  value,
                }))}
              />
            </Form.Item>
            <p>采纳、一致、互补均纳入预研证据。重新裁决后旧草案需重建。</p>
            <Form.Item label="审核人标识" name="reviewer" rules={required}>
              <Input maxLength={60} />
            </Form.Item>
            <Form.Item label="理由与条件差异" name="note" rules={required}>
              <Input.TextArea maxLength={400} />
            </Form.Item>
            <Button htmlType="submit" type="primary" loading={busy}>
              记录裁决
            </Button>
          </Form>
        )}
      </Drawer>
    </section>
  );
}
