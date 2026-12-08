import { useEffect } from 'react';
import type { ReactNode } from 'react';
import { X } from 'lucide-react';
import { IconButton } from './UI';

export function Modal({ open, title, onClose, children, width = '680px' }: { open: boolean; title: string; onClose: () => void; children: ReactNode; width?: string }) {
  useEffect(() => {
    if (!open) return;
    function onKeyDown(event: KeyboardEvent) { if (event.key === 'Escape') onClose(); }
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-panel" role="dialog" aria-modal="true" aria-label={title} style={{ maxWidth: width }} onClick={(event) => event.stopPropagation()}>
        <div className="modal-panel__header">
          <h3>{title}</h3>
          <IconButton className="ghost" title="Đóng" aria-label="Đóng" onClick={onClose}><X size={18} /></IconButton>
        </div>
        <div className="modal-panel__body">{children}</div>
      </div>
    </div>
  );
}
