import { useEffect, useState } from "react";
import { Alert, Button, Card, Space, Table, Tag, Typography } from "antd";
import { Link } from "react-router-dom";
import evidence from "../modelComparison.json";

export default function ModelComparison() {
  const [ready, setReady] = useState(false);
  useEffect(() => {
    let current = true;
    fetch("/api/ml/health", { cache: "no-store" })
      .then(async (r) => r.ok && (await r.json()).research_only === true)
      .then((ok) => { if (current) setReady(ok); })
      .catch(() => { if (current) setReady(false); });
    return () => { current = false; };
  }, []);
  return <Space direction="vertical" size="large" style={{ width: "100%" }}>
    <Typography.Title level={3}>Режимы прогноза и сравнение моделей</Typography.Title>
    <Alert type="warning" showIcon message="Рабочие закупки рассчитываются опубликованной статистической моделью. ML — исследовательский режим; не меняет заказы и остатки." />
    <Card title="Статистический режим"><Typography.Paragraph>Хольт–Уинтерс, Кростон и сезонный прогноз, версии моделей, прогноз P50/P80/P95 и расчёт закупок.</Typography.Paragraph><Link to="/forecast"><Button type="primary">Прогноз спроса</Button></Link></Card>
    <Card title="ML — изолированный режим" extra={<Tag color={ready ? "green" : "default"}>{ready ? "Сервис готов" : "Не подключён"}</Tag>}>
      <Typography.Paragraph>ONNX-инференс с отдельным исследовательским ключом. Веса хранятся отдельно, сервис включается локально по инструкции.</Typography.Paragraph>
      {ready && <Button href="/ml/" target="_blank" rel="noopener noreferrer">Открыть ML-консоль</Button>}
    </Card>
    <Card title="Сравнение на одинаковом реальном тесте">
      <Typography.Paragraph>{evidence.cohort}. Единица измерения — евро, не число стеблей.</Typography.Paragraph>
      <Table rowKey="label" pagination={false} dataSource={evidence.columns} columns={[
        { title: "Режим", dataIndex: "label" },
        { title: "WAPE ↓", dataIndex: "wape", render: (v: number) => `${(v * 100).toFixed(2)}%` },
        { title: "Смещение", dataIndex: "bias", render: (v: number) => `${(v * 100).toFixed(2)}%` },
        { title: "MAE, € ↓", dataIndex: "mae", render: (v: number) => v.toFixed(2) },
      ]} />
      <Alert style={{ marginTop: 16 }} type="info" message="ML снизил WAPE, но чаще занижает оборот. Это тест ядра статистической модели без ERP-календаря и погоды на ранее использованном периоде. Результат не доказывает эффективность закупок по стеблям." />
    </Card>
    <Card title="Базовая редакция"><Typography.Paragraph>Автономное приложение Flask + SQLite входит в проект (editions/basic/app), использует среднее продаж за 14 дней и запускается отдельно.</Typography.Paragraph></Card>
  </Space>;
}
