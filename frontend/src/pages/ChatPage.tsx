import { ArrowUpRight, Bot, Copy, GraduationCap, Menu, MessageCircle, Moon, Plus, Send, Sparkles, Star, Sun, X } from 'lucide-react';
import { Fragment, FormEvent, KeyboardEvent, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { askQuestion, createChatSession, getChatHistory, submitFeedback } from '../api/public';
import { Button, GlassCard, Input, Select, TextArea } from '../components/UI';
import { useToast } from '../hooks/useToast';
import { useTheme } from '../context/ThemeContext';
import { errorMessage } from '../lib/error';
import { storage } from '../lib/storage';
import type { ChatResponse, ConversationSession, MessageHistoryItem } from '../types';

interface StoredSession {conversation_id:string;access_token:string;expires_at:string;}
const suggestions = [
  'Các phương thức xét tuyển đại học chính quy tại TNUT?',
  'Làm thế nào để tra cứu thông tin học phí?',
  'Các chương trình đào tạo từ xa tại trường?',
];
export default function ChatPage() {
  const [session,setSession] = useState<StoredSession|null>(null);
  const [messages,setMessages] = useState<MessageHistoryItem[]>([]);
  const [question,setQuestion] = useState('');
  const [topK,setTopK] = useState('5');
  const [cohort,setCohort] = useState('');
  const [academicYear,setAcademicYear] = useState('');
  const [asOf,setAsOf] = useState('');
  const [loading,setLoading] = useState(false);
  const [starting,setStarting] = useState(true);
  const [feedbackFor,setFeedbackFor] = useState<string|null>(null);
  const [rating,setRating] = useState(5);
  const [submittingFeedback,setSubmittingFeedback] = useState(false);
  const [comment,setComment] = useState('');
  const [settingsOpen,setSettingsOpen] = useState(false);
  const {theme,toggleTheme} = useTheme();
  const {push}=useToast();
  const endRef = useRef<HTMLDivElement|null>(null);
  const questionRef = useRef<HTMLTextAreaElement|null>(null);
  const initialized = useRef(false);

  async function newSession() {
    setStarting(true);
    try {
      const created:ConversationSession=await createChatSession();
      const state={conversation_id:created.conversation_id,access_token:created.access_token,expires_at:created.expires_at};
      storage.setChatSession(JSON.stringify(state));
      setSession(state);setMessages([]);
    } catch(error) {push({kind:'error',title:'Không thể tạo phiên chat',message:errorMessage(error)});}
    finally {setStarting(false);}
  }
  useEffect(()=>{
    if (initialized.current) return;
    initialized.current = true;
    async function init(){
      try {
        const stored=storage.getChatSession();
        if(stored){
          const value:StoredSession=JSON.parse(stored);
          if(value?.conversation_id&&value?.access_token&&new Date(value.expires_at).getTime()>Date.now()){
            const history=await getChatHistory(value.conversation_id,value.access_token);
            setSession(value);setMessages(history);setStarting(false);return;
          }
        }
      }catch{storage.clearChatSession();}
      await newSession();
    }
    void init();
  },[]);
  useEffect(()=>{endRef.current?.scrollIntoView({behavior:'smooth',block:'end'});},[messages.length,loading]);
  useEffect(()=>{
    const field=questionRef.current;
    if (!field) return;
    field.style.height='auto';
    const maxHeight=148;
    field.style.height=`${Math.min(field.scrollHeight,maxHeight)}px`;
    field.style.overflowY=field.scrollHeight>maxHeight?'auto':'hidden';
  },[question]);
  function handleQuestionKeyDown(event:KeyboardEvent<HTMLTextAreaElement>){
    if (event.key==='Enter'&&!event.shiftKey&&!event.nativeEvent.isComposing){
      event.preventDefault();
      if (!starting&&!loading&&question.trim()) event.currentTarget.form?.requestSubmit();
    }
  }
  async function send(value:string){
    if(!session||!value.trim()||loading)return;
    const clean=value.trim();setQuestion('');setLoading(true);
    try{
      const result:ChatResponse=await askQuestion({conversation_id:session.conversation_id,question:clean,top_k:Number(topK),cohort:cohort.trim()||undefined,academic_year:academicYear.trim()||undefined,as_of:asOf||undefined},session.access_token);
      const now=new Date().toISOString();
      setMessages(prev=>[...prev,{message_id:result.user_message_id,role:'user',content:clean,created_at:now,sources:[]},{message_id:result.assistant_message_id,role:'assistant',content:result.answer,answer_status:result.answer_status,created_at:now,sources:result.sources,as_of:result.as_of}]);
    }catch(error){setQuestion(clean);push({kind:'error',title:'Không thể gửi câu hỏi',message:errorMessage(error)});}
    finally{setLoading(false);}
  }
  function onSubmit(e:FormEvent){e.preventDefault();void send(question);}
  async function copyAnswer(text:string){
    try {
      if (!navigator.clipboard?.writeText) throw new Error('Chức năng sao chép yêu cầu HTTPS hoặc localhost.');
      await navigator.clipboard.writeText(text);
      push({kind:'success',title:'Đã sao chép câu trả lời'});
    } catch(error){push({kind:'error',title:'Không thể sao chép',message:errorMessage(error)});}
  }
  async function sendFeedback(){
    if(!session||!feedbackFor||submittingFeedback)return;
    setSubmittingFeedback(true);
    try{
      await submitFeedback(feedbackFor,session.access_token,{conversation_id:session.conversation_id,rating,comment:comment.trim()||undefined});
      setMessages(prev=>prev.map(message=>message.message_id===feedbackFor?{...message,rating}:message));
      push({kind:'success',title:'Cảm ơn bạn đã đánh giá'});setFeedbackFor(null);setComment('');setRating(5);
    }
    catch(error){push({kind:'error',title:'Không thể gửi đánh giá',message:errorMessage(error)});}
    finally{setSubmittingFeedback(false);}
  }
  return <div className="student-shell">
    <header className="student-topbar glass-card">
      <div className="sidebar__brand"><div className="sidebar__logo"><GraduationCap size={23}/></div><div><strong>TNUT AI Assistant</strong><span>Trợ lý thông tin cho sinh viên</span></div></div>
      <div className="row-actions"><button className="icon-button ghost" title="Đổi giao diện sáng/tối" onClick={toggleTheme}>{theme==='light'?<Moon size={19}/>:<Sun size={19}/>}</button><Link className="button secondary student-admin-link" to="/admin/login">Quản trị <ArrowUpRight size={16}/></Link></div>
    </header>
    <main className="student-main">
      <aside className="student-intro glass-card"><div className="student-intro__eyebrow"><span className="live-dot"/> TNUT • UNIVERSITY ASSISTANT</div><div className="intro-bot"><Bot size={38}/></div><h1>Chào bạn! <span>✦</span><br/>Mình có thể giúp gì?</h1><p>Hỏi đáp về tuyển sinh, đào tạo, học phí và những thông tin công khai đã được nhà trường xác minh.</p><div className="student-intro__features"><span><Sparkles size={15}/> Nguồn tin có trích dẫn</span><span><MessageCircle size={15}/> Hỗ trợ hỏi đáp</span></div><div className="intro-disclaimer">Chỉ trả lời dựa trên tài liệu đã được kiểm duyệt. Với nội dung quan trọng, hãy đối chiếu văn bản gốc.</div></aside>
      <section className={`student-chat glass-card${settingsOpen ? ' student-chat--with-settings' : ''}${messages.length === 0 ? ' student-chat--empty' : ''}`}>
        <div className="student-chat__header"><div><strong><span className="live-dot"/> Hỏi đáp TNUT</strong><p>Đặt câu hỏi và nhận câu trả lời có trích dẫn</p></div><div className="row-actions"><Button className="secondary compact" onClick={()=>setSettingsOpen(v=>!v)} title="Tùy chỉnh ngữ cảnh"><Menu size={16}/> <span className="settings-text">Ngữ cảnh</span></Button><Button className="secondary compact" onClick={()=>void newSession()}><Plus size={16}/> <span className="settings-text">Chat mới</span></Button></div></div>
        {settingsOpen&&<div className="student-settings"><label><span>Khóa</span><Input value={cohort} onChange={e=>setCohort(e.target.value)} maxLength={20} placeholder="Ví dụ: K62"/></label><label><span>Năm học</span><Input value={academicYear} onChange={e=>setAcademicYear(e.target.value)} maxLength={9} placeholder="2026-2027"/></label><label><span>Tra cứu tại ngày (để trống = hiện hành)</span><Input type="date" value={asOf} max={new Date(Date.now()-new Date().getTimezoneOffset()*60000).toISOString().slice(0,10)} onChange={e=>setAsOf(e.target.value)}/></label><label><span>Độ sâu tìm kiếm</span><Select value={topK} onChange={e=>setTopK(e.target.value)}>{[3,5,8,10].map(k=><option key={k} value={k}>Top {k}</option>)}</Select></label></div>}
        <div className="student-chat__body" aria-live="polite">
          {starting?<div className="empty-state">Đang kết nối tới hệ thống...</div>:messages.length===0?<div className="welcome-panel"><div className="welcome-panel__icon"><Sparkles size={25}/></div><h2>Bạn muốn tìm hiểu điều gì?</h2><p>Chọn một gợi ý bên dưới hoặc nhập câu hỏi của riêng bạn.</p><div className="suggestion-grid">{suggestions.map(item=><button key={item} disabled={loading} onClick={()=>void send(item)}>{item}<ArrowUpRight size={15}/></button>)}</div></div>:<div className="chat-messages">
            {messages.map(item=><article className={`bubble bubble--${item.role}`} key={item.message_id}>
              <div className="bubble__role">{item.role==='user'?'Bạn':'TNUT AI'}</div>{item.role==='assistant'&&item.as_of&&<div className="muted micro">Tra cứu lịch sử tại ngày {item.as_of}</div>}<div className="bubble-text">{item.content}</div>
              {item.role==='assistant'&&<>
                {item.sources?.length>0&&<div className="citation-list">{item.sources.map(source=><Fragment key={source.chunk_id}>{source.source_url?<a className="citation-chip" href={source.source_url} target="_blank" rel="noopener noreferrer">{source.document_title}{source.page_number?` · tr.${source.page_number}`:''}<ArrowUpRight size={12}/></a>:<span className="citation-chip">{source.document_title}</span>}{source.video_url&&<a className="citation-chip" href={source.video_url} target="_blank" rel="noopener noreferrer">Xem video YouTube <ArrowUpRight size={12}/></a>}</Fragment>)}</div>}
                <div className="answer-actions"><button onClick={()=>void copyAnswer(item.content)}><Copy size={14}/> Sao chép</button><button className={item.rating?'feedback-done':''} disabled={!!item.rating} title={item.rating?`Đã đánh giá ${item.rating}/5 sao`: 'Đánh giá câu trả lời'} onClick={()=>{setFeedbackFor(item.message_id);setRating(5);setComment('');}}><Star size={14}/> {item.rating?`Đã đánh giá ${item.rating}/5`:'Đánh giá'}</button></div>
              </>}
            </article>)}
            {loading&&<div className="bubble bubble--assistant bubble--loading"><span className="dots"><i/><i/><i/></span> Đang tìm thông tin...</div>}
            <div ref={endRef}/>
          </div>}
        </div>
        <form onSubmit={onSubmit} className="student-chat__composer"><textarea ref={questionRef} className="student-chat__question" rows={1} aria-label="Câu hỏi của bạn" placeholder="Nhập câu hỏi về TNUT..." value={question} onChange={e=>setQuestion(e.target.value)} onKeyDown={handleQuestionKeyDown} maxLength={2000} disabled={starting||loading||!session}/><Button type="submit" disabled={loading||starting||!question.trim()||!session}><Send size={18}/><span>Gửi</span></Button></form>
        <div className="composer-note">Enter để gửi · Shift+Enter xuống dòng · AI có thể thiếu thông tin, hãy kiểm tra nguồn.</div>
      </section>
    </main>
    {feedbackFor&&<div className="modal-backdrop" onClick={()=>setFeedbackFor(null)}><div className="modal-panel" onClick={e=>e.stopPropagation()}><div className="modal-panel__header"><h3>Đánh giá câu trả lời</h3><button className="icon-button ghost" onClick={()=>setFeedbackFor(null)} aria-label="Đóng"><X size={18}/></button></div><div className="modal-panel__body"><div className="detail-stack"><div><span>Chấm điểm</span><div className="feedback-stars" role="radiogroup" aria-label="Chấm điểm câu trả lời">{[1,2,3,4,5].map(x=><button type="button" key={x} role="radio" aria-label={`${x} sao`} aria-checked={rating===x} onClick={()=>setRating(x)}><Star className={x<=rating?'star-filled':''}/></button>)}</div><span className="muted micro">{rating}/5 sao</span></div><label><span>Nhận xét (không bắt buộc)</span><TextArea rows={3} value={comment} onChange={e=>setComment(e.target.value)} maxLength={1000}/></label><div className="row-actions end"><Button className="secondary" onClick={()=>setFeedbackFor(null)}>Hủy</Button><Button disabled={submittingFeedback} onClick={()=>void sendFeedback()}><Star size={16}/> Gửi đánh giá</Button></div></div></div></div></div>}
  </div>;
}
