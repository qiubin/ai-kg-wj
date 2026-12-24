import { expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import { uploadDocuments } from '../../api/documents';

vi.mock('../../api/client', () => ({ api: { post: vi.fn() } }));

it('uploads each selected document once and continues after a file is rejected', async () => {
  const post = vi.mocked(api.post);
  post
    .mockResolvedValueOnce({ data: { id: 'first' } })
    .mockRejectedValueOnce({ response: { data: { detail: '不支持的文件类型' } } })
    .mockResolvedValueOnce({ data: { id: 'last' } });

  const files = ['first.txt', 'invalid.bin', 'last.txt'].map((name) => new File(['test'], name));
  const progress = vi.fn();
  const result = await uploadDocuments(files, progress);

  const requests = post.mock.calls.map(([path, form]) => {
    if (!(form instanceof FormData)) throw new Error('Expected a multipart request');
    const names = form.getAll('file').map((item) => typeof item === 'string' ? item : item.name);
    return [path, names];
  });
  expect(requests).toEqual(files.map((file) => ['/documents/upload', [file.name]]));
  expect(progress.mock.calls).toEqual([[1], [2], [3]]);
  expect(result).toEqual({
    uploaded: 2,
    failures: [{ name: 'invalid.bin', reason: '不支持的文件类型' }],
  });
});
