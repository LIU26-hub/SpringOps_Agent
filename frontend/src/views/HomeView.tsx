import { useState } from "react";
import type { FormEvent } from "react";
import { api } from "../api";

const SAMPLE = {
  service: "seatflow",
  environment: "local",
  title: "SeatFlow 登录接口 5xx 升高",
  symptom:
    "SeatFlow 登录接口最近出现大量 5xx，错误率升到约 10%，请求响应变慢；同期没有发布。",
};

export function HomeView({ onCreated }: { onCreated: (taskId: string) => void }) {
  const [service, setService] = useState("");
  const [environment, setEnvironment] = useState("local");
  const [title, setTitle] = useState("");
  const [symptom, setSymptom] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function fillSample() {
    setService(SAMPLE.service);
    setEnvironment(SAMPLE.environment);
    setTitle(SAMPLE.title);
    setSymptom(SAMPLE.symptom);
    setError(null);
  }

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    if (!service.trim() || !symptom.trim()) {
      setError("请填写服务名和故障现象。");
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const response = await api.createIncident({
        service: service.trim(),
        environment: environment.trim() || "local",
        symptom: symptom.trim(),
        title: title.trim() || undefined,
      });
      onCreated(response.taskId);
    } catch (err) {
      setError(
        err instanceof TypeError
          ? "无法连接后端服务，请确认 FastAPI 已启动在 8000 端口。"
          : err instanceof Error
            ? err.message
            : "创建任务失败",
      );
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="home">
      <section className="hero">
        <div className="eyebrow">
          <span className="live-dot" />
          AI FAILURE INVESTIGATION
        </div>
        <h1>
          把一次故障调查，
          <br />
          变成一条<span className="gradient-text">可追溯的证据链。</span>
        </h1>
        <p className="hero__copy">
          提交服务与故障现象，SpringOps Agent 会生成候选根因、调用只读工具取证，
          并输出带有证据引用、时间线和处置建议的诊断报告。
        </p>
        <div className="hero__steps">
          <div className="step-card">
            <span className="step-index">01</span>
            <strong>候选假设</strong>
            <p>在查数据之前先列出可被证伪的故障机制。</p>
          </div>
          <div className="step-card">
            <span className="step-index">02</span>
            <strong>受控取证</strong>
            <p>通过统一 Harness 调用指标、日志与变更查询。</p>
          </div>
          <div className="step-card">
            <span className="step-index">03</span>
            <strong>证据报告</strong>
            <p>每条结论都必须引用证据，无法确认就明确说明。</p>
          </div>
        </div>
      </section>

      <section className="create-panel panel">
        <div className="panel-heading">
          <div>
            <span className="kicker">NEW INVESTIGATION</span>
            <h2>发起一次故障调查</h2>
          </div>
          <button type="button" className="ghost-button" onClick={fillSample}>
            填入 SeatFlow 示例
          </button>
        </div>

        <form className="incident-form" onSubmit={handleSubmit}>
          <div className="form-grid">
            <label className="field">
              <span>
                服务名 <em>*</em>
              </span>
              <input
                value={service}
                onChange={(event) => setService(event.target.value)}
                placeholder="例如 seatflow"
                autoComplete="off"
              />
            </label>
            <label className="field">
              <span>环境</span>
              <select
                value={environment}
                onChange={(event) => setEnvironment(event.target.value)}
              >
                <option value="local">local</option>
                <option value="staging">staging</option>
                <option value="prod">prod</option>
              </select>
            </label>
          </div>

          <label className="field">
            <span>任务标题（可选）</span>
            <input
              value={title}
              onChange={(event) => setTitle(event.target.value)}
              placeholder="留空时自动使用故障现象前 80 个字符"
            />
          </label>

          <label className="field">
            <span>
              故障现象 <em>*</em>
            </span>
            <textarea
              value={symptom}
              onChange={(event) => setSymptom(event.target.value)}
              rows={4}
              placeholder="描述看到了什么异常、从什么时候开始、有没有发布或变更。"
            />
          </label>

          {error && <div className="alert alert--danger">{error}</div>}

          <div className="form-actions">
            <button type="submit" className="primary-button" disabled={submitting}>
              {submitting ? (
                <>
                  <span className="spinner" /> 正在提交…
                </>
              ) : (
                <>
                  开始调查
                  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                    <path d="M5 12h14M13 6l6 6-6 6" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
                  </svg>
                </>
              )}
            </button>
            <span className="form-hint">任务会立即创建，调查在后台运行，页面自动刷新进度。</span>
          </div>
        </form>
      </section>
    </div>
  );
}
