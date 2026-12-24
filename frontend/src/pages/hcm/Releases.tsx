import { useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { Alert, Button, Collapse, Empty, Radio, Select, Space, Table, Tag, message } from 'antd';
import { download, failure, request, shortTime, type Context, type Plan, type Batch } from './client';

const modes: Record<string, string> = {
  research: '预研成果',
  all: '专病整体',
  graph: '仅图谱',
  rules: '标准与规则',
};
const kinds: Record<string, string> = {
  statement: '预研陈述',
  draft: '试算草案',
  kg_node: '节点',
  kg_relationship: '关系',
  kg_standard: '单项标准',
  kg_rule: '规则',
};
const scenes: Record<string, string> = {
  normal: '正常回执',
  locked: '业务接管一项',
  echo: '仅回显编码',
  stale: '旧版本',
  partial: '缺少一项',
};
const actions: Record<string, string> = {
  load: '模拟装载',
  retry: '重试未完成项',
  verify: '核对模拟回执',
  activate: '启用演练版本',
  rollback: '撤回演练',
};
const next: Record<string, string[]> = {
  已冻结: ['load', 'rollback'],
  部分失败: ['retry', 'rollback'],
  已装载: ['verify', 'rollback'],
  验证失败: ['verify', 'rollback'],
  已验证: ['activate', 'verify', 'rollback'],
  已启用: ['rollback'],
};

export function Releases({ ws, refresh }: Context) {
  const [params] = useSearchParams();
  const [codes, setCodes] = useState([
    ws.codes.includes(params.get('code') || '') ? params.get('code')! : ws.codes[0],
  ]);
  const [mode, setMode] = useState(
    ['graph', 'rules'].includes(params.get('mode') || '') ? params.get('mode')! : 'all',
  );
  const [plan, setPlan] = useState<Plan>();
  const [batch, setBatch] = useState<Batch>();
  const [scene, choose] = useState('normal');
  const [busy, setBusy] = useState(false);
  const current = batch || plan;
  const available = batch ? next[batch.status] || [] : [];
  const reset = () => {
    setPlan(undefined);
    setBatch(undefined);
    choose('normal');
  };
  async function run(fn: () => Promise<void>) {
    setBusy(true);
    try {
      await fn();
      choose('normal');
    } catch (e) {
      failure(e);
    } finally {
      setBusy(false);
    }
  }
  function action(key: string) {
    void run(async () => {
      const path = '/batches' + (batch ? '/' + batch.id : '');
      const result = await request<Batch>(
        path,
        batch
          ? { action: key, scenario: key === 'activate' || key === 'rollback' ? 'normal' : scene }
          : { mode, codes, version: plan?.version },
      );
      setBatch(result);
      setPlan(undefined);
      await refresh();
      message.success('演练批次 · ' + result.status);
    });
  }
  return (
    <>
      <Alert
        type="warning"
        showIcon
        title="本地演练 · 不向 Oracle、Neo4j 或 CDSS 发送数据"
        description="预研成果与正式库已审核的 HCM 数据分开演练。装载、回执、启用与撤回均为本地模拟，不能证明真实系统已生效。"
      />
      <section>
        <div className="lab-row">
          <h2>发布范围</h2>
          <Tag color="gold">远端能力待联调</Tag>
        </div>
        <div className="lab-tools">
          {mode !== 'research' && (
            <Select
              mode="multiple"
              value={codes}
              style={{ minWidth: 250 }}
              disabled={busy}
              options={ws.codes.map((value) => ({ value }))}
              onChange={(v) => {
                reset();
                setCodes(v);
              }}
            />
          )}
          <Radio.Group
            optionType="button"
            disabled={busy}
            options={Object.entries(modes).map(([value, label]) => ({ value, label }))}
            value={mode}
            onChange={(e) => {
              reset();
              setMode(e.target.value);
              if (!codes.length || codes[0] === 'HCM') setCodes([ws.codes[0]]);
            }}
          />
          <Button
            type="primary"
            loading={busy}
            disabled={!codes.length}
            onClick={() =>
              run(async () => {
                reset();
                setPlan(await request('/preview', { mode, codes }));
              })
            }
          >
            展开依赖并预检
          </Button>
        </div>
        <p>
          {mode === 'research'
            ? '预研成果使用 HCM 概念标识，导出包含陈述、规则条件、依赖路径及试算轨迹。'
            : '两个编码分别选择，联合范围需要显式勾选。预检显示按图谱下游依赖展开的实际候选集合。'}
        </p>
        <Select
          style={{ width: '100%' }}
          disabled={busy}
          placeholder="查看历史演练批次"
          value={batch?.id}
          onChange={(id) =>
            run(async () => {
              const b = await request<Batch>('/batches/' + id);
              setBatch(b);
              setPlan(undefined);
              setCodes(b.mode === 'research' ? [ws.codes[0]] : b.codes);
              setMode(b.mode);
            })
          }
          options={ws.batches.map((b) => ({
            value: b.id,
            label:
              shortTime(b.created) +
              '　' +
              b.codes.join(' + ') +
              '　' +
              modes[b.mode] +
              '　' +
              b.status +
              ' · ' +
              b.id.slice(-6),
          }))}
        />
      </section>
      {current ? (
        <section>
          <div className="lab-row">
            <h2>
              {batch ? '演练 · ' + batch.status : '预检清单'}　{current.items.length} 项
            </h2>
            <Button
              onClick={() =>
                download('HCM-' + (batch?.id || '预检'), { environment: 'LOCAL_SIMULATION', ...current })
              }
            >
              导出逐项清单
            </Button>
          </div>
          <p>
            {current.codes.join(' + ')}　{modes[current.mode]}　版本 {current.version.slice(0, 14)}
          </p>
          <Space wrap>
            {Object.keys(kinds).map((k) => (
              <Tag color="cyan" key={k}>
                {kinds[k]}　{current.counts[k] || 0}
              </Tag>
            ))}
          </Space>
          {current.mode !== 'rules' && current.mode !== 'research' && (
            <p>
              病种直接关系 {current.direct.active_relationships} 条 · 展开后{' '}
              {current.counts.kg_relationship || 0} 条 · 清单额外纳入{' '}
              {current.items.filter((i) => i.origin === '下游').length} 个下游对象。
            </p>
          )}
          {!!current.excluded.length && (
            <Collapse
              size="small"
              items={[
                {
                  key: 'excluded',
                  label: '原预检范围中未进入依赖清单的对象 · ' + current.excluded.length,
                  children: <p>{current.excluded.join(' · ')}</p>,
                },
              ]}
            />
          )}
          {current.warnings.map((w, i) => (
            <p key={i}>{w}</p>
          ))}
          {current.blockers.map((w, i) => (
            <Alert key={i} title={w} type="error" />
          ))}
          <div className="lab-actions">
            {!batch && (
              <Button
                type="primary"
                disabled={!!current.blockers.length}
                loading={busy}
                onClick={() => action('freeze')}
              >
                冻结演练清单
              </Button>
            )}
            {available.some((a) => ['load', 'retry', 'verify'].includes(a)) && (
              <Select
                value={scene}
                style={{ width: 165 }}
                onChange={choose}
                options={(available.includes('verify')
                  ? ['normal', 'echo', 'stale', 'partial']
                  : ['normal', 'locked']
                ).map((value) => ({ value, label: scenes[value] }))}
              />
            )}
            {available.map((a, i) => (
              <Button
                key={a}
                type={i ? 'default' : 'primary'}
                danger={a === 'rollback'}
                disabled={busy}
                onClick={() => action(a)}
              >
                {actions[a]}
              </Button>
            ))}
          </div>
          {batch?.events.map((e, i) => (
            <p key={i}>
              {shortTime(e.time)}　{actions[e.action]} · {scenes[e.scenario]} → {e.status}　{e.detail}
            </p>
          ))}
          <Table
            rowKey="id"
            size="small"
            scroll={{ x: 760 }}
            dataSource={current.items}
            pagination={{ pageSize: 10, showSizeChanger: false }}
            columns={[
              {
                title: '对象',
                render: (_, r) => kinds[r.kind],
                filters: Object.entries(kinds).map(([value, text]) => ({ value, text })),
                onFilter: (v, r) => v === r.kind,
              },
              {
                title: '来源',
                dataIndex: 'origin',
                filters: ['直接', '下游', '引用', '标准', '规则', '预研'].map((value) => ({
                  text: value,
                  value,
                })),
                onFilter: (v, r) => r.origin === v,
              },
              { title: '名称 / 关系路径', dataIndex: 'name' },
              { title: '本地 ID', dataIndex: 'id' },
              { title: '版本', render: (_, r) => r.version.slice(0, 8) },
              {
                title: '模拟回执',
                render: (_, r) => batch?.receipts[r.id] || '待处理',
                filters: ['业务接管', '已装载', '已撤回'].map((value) => ({ text: value, value })),
                onFilter: (v, r) => batch?.receipts[r.id] === v,
              },
            ]}
          />
        </section>
      ) : (
        <section>
          <Empty description="选择编码和范围进行预检，或打开历史批次" />
        </section>
      )}
    </>
  );
}
