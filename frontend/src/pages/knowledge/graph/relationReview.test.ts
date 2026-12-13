import { describe, expect, it, vi } from 'vitest';
import { confirmStatement, readClaims, reviewScopes } from './relationReview';

describe('关系审核', () => {
  it.each([0, 1, 2])('仅提交陈述索引 %i 及审核令牌，保存成功后刷新', async index => {
    const update = vi.fn().mockResolvedValue({});
    const refresh = vi.fn();
    await confirmStatement({ id: 'edge', review_token: 'token' }, index, update, refresh);
    expect(update).toHaveBeenCalledWith('edge', {
      status: 'active', confirm_claim: index, review_token: 'token',
    });
    expect(refresh).toHaveBeenCalledOnce();
    expect(update.mock.invocationCallOrder[0]).toBeLessThan(refresh.mock.invocationCallOrder[0]);
  });

  it('失效或缺失令牌不能当作确认成功', async () => {
    const update = vi.fn().mockRejectedValue(new Error('已变化'));
    const refresh = vi.fn();
    await expect(confirmStatement({ id: 'e' }, 0, update, refresh)).rejects.toThrow('刷新');
    expect(update).not.toHaveBeenCalled();
    await expect(confirmStatement({ id: 'e', review_token: 'old' }, 1, update, refresh)).rejects.toThrow('已变化');
    expect(refresh).not.toHaveBeenCalled();
  });

  it.each(['other_statements', 'unreviewed_claims'])('跨文档来源和原始序号保持一致 %s', field => {
    const other = { quote: '儿童', span: { doc_id: 'child', page_no: 5 } };
    const data = readClaims(JSON.stringify({ doc_id: 'adult', [field]: [null, other] }));
    expect(data.claims[1]).toEqual(other);
    expect(data.source?.doc_id).toBe('adult');
    expect(readClaims('invalid').claims).toEqual([]);
  });

  it('审核状态和证据状态分别计数，未请求直引初筛时隐藏数量', () => {
    const options = reviewScopes({ total_all: 10, issue_total: 2, usable_total: 3, unsupported_total: 5 });
    expect(Object.fromEntries(options.map(item => [item.value, item.label]))).toEqual({
      all: '全部 (10)', issues: '待核对 (2)', usable: '证据可用 (3)',
      unsupported: '证据待核 (5)', evidence: '按引文', literal: '直引初筛',
    });
    expect(reviewScopes({ literal_total: 0 }).find(s => s.value === 'literal')?.label).toBe('直引初筛 (0)');
  });
});
