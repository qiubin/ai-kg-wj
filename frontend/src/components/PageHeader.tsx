import type { ReactNode } from 'react';

export function PageHeader({ title, count, children }: {
  title: string;
  count?: number;
  children?: ReactNode;
}) {
  return (
    <header className="tpl-main-header">
      <h2 className="tpl-main-title inline-title">
        {title}
        {count !== undefined && <span className="tpl-pill tpl-pill-teal">{count.toLocaleString()}</span>}
      </h2>
      {children}
    </header>
  );
}
