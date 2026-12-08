import { BarChart3, Bot, CircleHelp, FileStack, GitPullRequestArrow, LogOut, Menu, MessageCircleMore, Moon, PanelLeftClose, ShieldCheck, Star, Sun, X } from 'lucide-react';
import { useEffect, useState } from 'react';
import { NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import { api } from '../api/client';
import { useTheme } from '../context/ThemeContext';

const items = [
  { to: '/admin/dashboard', label: 'Tổng quan', icon: BarChart3, group: 'HỆ THỐNG' },
  { to: '/admin/documents', label: 'Kho tài liệu', icon: FileStack },
  { to: '/admin/web-review', label: 'Web Review', icon: ShieldCheck },
  { to: '/admin/publication', label: 'RAG Publication', icon: GitPullRequestArrow },
  { to: '/admin/feedback', label: 'Đánh giá', icon: Star, group: 'CHẤT LƯỢNG' },
  { to: '/admin/unanswered', label: 'Câu hỏi chưa trả lời', icon: CircleHelp },
  { to: '/chat', label: 'Chatbot sinh viên', icon: MessageCircleMore, group: 'KHÁC' },
];

export default function AdminLayout() {
  const { user, signOut } = useAuth();
  const { theme, toggleTheme } = useTheme();
  const navigate = useNavigate();
  const location = useLocation();
  const [mobileOpen,setMobileOpen] = useState(false);
  const [apiHealthy,setApiHealthy] = useState<boolean|null>(null);
  const [collapsed,setCollapsed] = useState(false);
  useEffect(() => setMobileOpen(false), [location.pathname]);
  useEffect(() => {
    let mounted = true;
    async function check() {
      try { await api.get('/health/db'); if (mounted) setApiHealthy(true); }
      catch { if (mounted) setApiHealthy(false); }
    }
    void check();
    const timer = window.setInterval(() => { if (!document.hidden) void check(); }, 60000);
    return () => { mounted = false; window.clearInterval(timer); };
  }, []);
  return <div className={`admin-shell ${collapsed?'admin-shell--collapsed':''}`}>
    <div className={`sidebar-overlay ${mobileOpen?'visible':''}`} onClick={()=>setMobileOpen(false)} aria-hidden="true"/>
    <aside className={`sidebar glass-card ${mobileOpen?'sidebar--open':''}`} aria-label="Menu quản trị">
      <div className="sidebar__brand">
        <div className="sidebar__logo"><Bot size={22}/></div>
        {!collapsed && <div><strong>TNUT AI</strong><span>Assistant Console</span></div>}
        <button className="icon-button ghost sidebar__close" aria-label="Đóng menu" onClick={()=>setMobileOpen(false)}><X size={20}/></button>
      </div>
      <div className="sidebar__section"><span>{!collapsed?'QUẢN TRỊ THÔNG MINH':'•••'}</span></div>
      <nav className="sidebar__nav">
        {items.map(({to,label,icon:Icon,group})=><div key={to}>
          {group && !collapsed && <div className="nav-group-label">{group}</div>}
          <NavLink to={to} title={label} className={({isActive})=>`nav-link ${isActive?'active':''}`}>
            <Icon size={19}/>{!collapsed&&<span>{label}</span>}
          </NavLink>
        </div>)}
      </nav>
      <div className="sidebar__footer">
        {!collapsed && <div className="sidebar__user"><strong>{user?.username??'Admin'}</strong><span>Quản trị viên</span></div>}
        <button className="button secondary sidebar__signout" title="Đăng xuất" onClick={()=>{signOut();navigate('/admin/login');}}><LogOut size={17}/>{!collapsed&&<span>Đăng xuất</span>}</button>
      </div>
    </aside>
    <div className="workspace">
      <header className="app-topbar glass-card">
        <div className="topbar-left">
          <button className="icon-button ghost mobile-menu-btn" title="Mở menu" aria-label="Mở menu" onClick={()=>setMobileOpen(true)}><Menu size={22}/></button>
          <button className="icon-button ghost desktop-collapse-btn" aria-label="Thu gọn menu" onClick={()=>setCollapsed(v=>!v)}><PanelLeftClose size={20}/></button>
          <div><span className="topbar-eyebrow">TNUT AI ASSISTANT</span><strong>Không gian quản trị</strong></div>
        </div>
        <div className="topbar-right">
          <span className="topbar-online"><i className={`live-dot ${apiHealthy===false?"offline":""}`}/> {apiHealthy===null?"Đang kiểm tra API":apiHealthy?"API hoạt động":"API gián đoạn"}</span>
          <button className="icon-button ghost theme-toggle" title={theme==='light'?'Chuyển sang nền tối':'Chuyển sang nền sáng'} aria-label="Đổi giao diện sáng tối" onClick={toggleTheme}>{theme==='light'?<Moon size={19}/>:<Sun size={19}/>}</button>
          <div className="topbar-avatar" title={user?.username}>{(user?.username??'A').slice(0,1).toUpperCase()}</div>
        </div>
      </header>
      <main className="content-shell"><Outlet/></main>
      <footer className="app-footer">TNUT AI Assistant · Hệ thống hỏi đáp và quản trị tri thức</footer>
    </div>
  </div>;
}
