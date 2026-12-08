import { ShieldEllipsis } from 'lucide-react';
import { FormEvent, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import { useToast } from '../hooks/useToast';
import { Button, GlassCard, Input } from '../components/UI';

export default function AdminLoginPage() {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [loading, setLoading] = useState(false);
  const { signIn } = useAuth();
  const navigate = useNavigate();
  const { push } = useToast();

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    setLoading(true);
    try {
      await signIn(username, password);
      push({ kind: 'success', title: 'Đăng nhập thành công' });
      navigate('/admin/dashboard');
    } catch (error: any) {
      push({ kind: 'error', title: 'Đăng nhập thất bại', message: error?.response?.data?.detail || 'Vui lòng kiểm tra lại tài khoản.' });
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="hero-layout">
      <div className="hero-layout__content">
        <div className="hero-copy">
          <span className="eyebrow">TNUT AI Assistant</span>
          <h1>Giao diện quản trị hiện đại cho kho tri thức và RAG</h1>
        </div>

        <GlassCard className="login-card">
          <div className="login-card__title">
            <div className="sidebar__logo"><ShieldEllipsis size={22} /></div>
            <div>
              <strong>Đăng nhập quản trị</strong>
              <span>JWT Admin • FastAPI Backend</span>
            </div>
          </div>

          <form onSubmit={handleSubmit} className="form-grid">
            <label>
              <span>Tên đăng nhập</span>
              <Input value={username} onChange={(e) => setUsername(e.target.value)} placeholder="admin" required />
            </label>
            <label>
              <span>Mật khẩu</span>
              <Input type="password" value={password} onChange={(e) => setPassword(e.target.value)} placeholder="••••••••" required />
            </label>
            <Button type="submit" disabled={loading}>
              <ShieldEllipsis size={16} />
              <span>{loading ? 'Đang xác thực...' : 'Đăng nhập'}</span>
            </Button>
          </form>
        </GlassCard>
      </div>
    </div>
  );
}
