import type { ButtonHTMLAttributes, InputHTMLAttributes, ReactNode, SelectHTMLAttributes, TextareaHTMLAttributes } from 'react';
import { cn } from '../lib/format';

export function GlassCard({ children, className }: { children: ReactNode; className?: string }) {
  return <section className={cn('glass-card', className)}>{children}</section>;
}

export function SectionHeader({ title, subtitle, action }: { title: string; subtitle?: string; action?: ReactNode }) {
  return (
    <div className="section-header">
      <div>
        <h2>{title}</h2>
        {subtitle ? <p>{subtitle}</p> : null}
      </div>
      {action}
    </div>
  );
}

export function Button({ className, children, ...props }: ButtonHTMLAttributes<HTMLButtonElement>) {
  return <button className={cn('button', className)} {...props}>{children}</button>;
}

export function IconButton({ className, children, ...props }: ButtonHTMLAttributes<HTMLButtonElement>) {
  return <button className={cn('icon-button', className)} {...props}>{children}</button>;
}

export function Input(props: InputHTMLAttributes<HTMLInputElement>) {
  return <input className="input" {...props} />;
}

export function TextArea(props: TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return <textarea className="textarea" {...props} />;
}

export function Select({ children, className, ...props }: SelectHTMLAttributes<HTMLSelectElement>) {
  return <select className={cn('input', className)} {...props}>{children}</select>;
}

export function Badge({ children, className }: { children: ReactNode; className?: string }) {
  return <span className={cn('badge', className)}>{children}</span>;
}

export function ToggleSwitch({ checked, disabled, onChange }: { checked: boolean; disabled?: boolean; onChange?: (next: boolean) => void }) {
  return (
    <button
      type="button"
      className={cn('toggle-switch', checked && 'toggle-switch--active')}
      disabled={disabled}
      onClick={() => !disabled && onChange?.(!checked)}
      role="switch"
      aria-checked={checked}
    >
      <span className="toggle-switch__thumb" />
    </button>
  );
}

export function StatCard({ title, value, caption, icon }: { title: string; value: ReactNode; caption?: string; icon?: ReactNode }) {
  return (
    <GlassCard className="stat-card">
      <div className="stat-card__top">
        <div>
          <span className="stat-card__title">{title}</span>
          <strong className="stat-card__value">{value}</strong>
        </div>
        {icon ? <div className="stat-card__icon">{icon}</div> : null}
      </div>
      {caption ? <span className="stat-card__caption">{caption}</span> : null}
    </GlassCard>
  );
}

export function EmptyState({ title, description }: { title: string; description?: string }) {
  return (
    <div className="empty-state">
      <strong>{title}</strong>
      {description ? <p>{description}</p> : null}
    </div>
  );
}

export function LoadingState({ label = 'Đang tải dữ liệu...' }: { label?: string }) {
  return <div className="loading-state">{label}</div>;
}
