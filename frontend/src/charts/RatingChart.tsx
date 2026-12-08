export function RatingChart({ distribution }: {distribution: Record<string, number>}) {
  const values = [1,2,3,4,5].map(stars => ({ stars, value: Number(distribution[String(stars)] || 0) }));
  const max = Math.max(1, ...values.map(v=>v.value));
  const total = values.reduce((sum, v) => sum+v.value, 0);
  return <div className="rating-chart" role="img" aria-label="Biểu đồ phân bố đánh giá từ 1 đến 5 sao">
    {values.slice().reverse().map(v => <div className="rating-row" key={v.stars}>
      <span>{v.stars} ★</span>
      <div className="rating-track"><div className="rating-bar" style={{width:`${v.value/max*100}%`}}/></div>
      <strong>{v.value}</strong>
    </div>)}
    <p className="muted micro">{total === 0 ? 'Chưa có lượt đánh giá nào.' : `${total} lượt đánh giá · dữ liệu trực tiếp từ PostgreSQL`}</p>
  </div>;
}
