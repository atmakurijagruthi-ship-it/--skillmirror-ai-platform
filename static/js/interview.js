/**
 * SkillMirror — Independent Interview Preparation JS
 * Handles role quick-select chips, Sarvam Bulbul TTS question playback,
 * Sarvam Saaras STT recording + editable transcript, interview charts,
 * and separate interview notification controls.
 */

document.addEventListener("DOMContentLoaded", () => {
  const csrfToken =
    document.querySelector('meta[name="csrf-token"]')?.getAttribute("content") || "";
  // 1. Role quick-select chips on Interview Dashboard
  const jobRoleInput = document.getElementById("job_role");
  document.querySelectorAll(".role-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      if (jobRoleInput) {
        jobRoleInput.value = chip.dataset.role || "";
        jobRoleInput.focus();
      }
    });
  });

  // Loading state on Start Mock Interview form
  const startForm = document.getElementById("interview-start-form");
  if (startForm) {
    startForm.addEventListener("submit", () => {
      const btn = document.getElementById("start-interview-btn");
      if (!btn || btn.disabled) return;
      if (jobRoleInput && !jobRoleInput.value.trim()) return;
      btn.disabled = true;
      btn.innerHTML = `<span class="btn-spinner" aria-hidden="true"></span><span>Generating Interview Questions...</span>`;
    });
  }

  // 2. AI Interviewer TTS Playback (Sarvam Bulbul v4 Flash)
  const ttsBtn = document.getElementById("tts-play-btn");
  const ttsLabel = document.getElementById("tts-btn-label");
  const ttsAudio = document.getElementById("tts-audio-player");
  const ttsStatus = document.getElementById("tts-status");
  const intQuestionText = document.getElementById("int-question-text");
  let cachedTtsUrl = null;

  if (ttsBtn && intQuestionText && ttsAudio) {
    ttsBtn.addEventListener("click", async () => {
      if (cachedTtsUrl) {
        ttsAudio.hidden = false;
        ttsAudio.currentTime = 0;
        ttsAudio.play().catch(() => {});
        return;
      }

      const endpoint = ttsBtn.dataset.endpoint;
      ttsBtn.disabled = true;
      if (ttsLabel) ttsLabel.textContent = "Generating AI Voice...";
      if (ttsStatus) ttsStatus.textContent = "";

      try {
        const res = await fetch(endpoint, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken },
          cache: "no-store",
          body: JSON.stringify({ text: intQuestionText.textContent.trim() }),
        });
        if (!res.ok) {
          const errData = await res.json().catch(() => ({}));
          throw new Error(errData.error || "Could not generate question audio.");
        }
        const blob = await res.blob();
        cachedTtsUrl = URL.createObjectURL(blob);
        ttsAudio.src = cachedTtsUrl;
        ttsAudio.hidden = false;
        ttsAudio.play().catch(() => {});
        if (ttsLabel) ttsLabel.textContent = "Replay Question Audio";
        if (ttsStatus) ttsStatus.textContent = "Sarvam Bulbul voice ready";
      } catch (err) {
        if (ttsStatus) {
          ttsStatus.textContent = err instanceof Error ? err.message : "Audio unavailable.";
        }
        if (ttsLabel) ttsLabel.textContent = "Play Question Audio (AI Voice)";
      } finally {
        ttsBtn.disabled = false;
      }
    });
  }

  // 3. Independent Interview Mic Recorder (Sarvam Saaras v4 STT)
  const recBtn = document.getElementById("int-record-btn");
  const recTimer = document.getElementById("int-record-timer");
  const recStatus = document.getElementById("int-voice-status");
  const recStatusText = document.getElementById("int-voice-status-text");
  const recPreview = document.getElementById("int-voice-preview");
  const intAnswerInput = document.getElementById("int-answer-input");
  const intWordCounter = document.getElementById("int-word-counter");
  const intAudioFilename = document.getElementById("int-audio-filename");
  const intDuration = document.getElementById("int-duration-seconds");

  if (intAnswerInput && intWordCounter) {
    const updateCount = () => {
      const trimmed = intAnswerInput.value.trim();
      const n = trimmed ? trimmed.split(/\s+/).length : 0;
      intWordCounter.textContent = n === 1 ? "1 word" : `${n} words`;
    };
    updateCount();
    intAnswerInput.addEventListener("input", updateCount);
  }

  document.querySelectorAll(".int-answer-form").forEach((form) => {
    form.addEventListener("submit", () => {
      if (intAnswerInput && !intAnswerInput.value.trim()) return;
      const btn = document.getElementById("int-submit-btn");
      if (!btn || btn.disabled) return;
      btn.disabled = true;
      btn.innerHTML = `<span class="btn-spinner" aria-hidden="true"></span><span>Evaluating Technical &amp; Behavioral Answer...</span>`;
    });
  });

  if (recBtn && recStatus && recStatusText) {
    const MAX_SECONDS = 29;
    const idleHtml = recBtn.innerHTML;
    let recorder = null;
    let stream = null;
    let chunks = [];
    let timer = null;
    let startTime = 0;
    let recording = false;

    const setStatus = (state, msg) => {
      recStatus.className = `voice-status status-${state}`;
      recStatusText.textContent = msg;
    };

    const cleanup = () => {
      if (timer) {
        clearInterval(timer);
        timer = null;
      }
      if (stream) {
        stream.getTracks().forEach((t) => t.stop());
        stream = null;
      }
    };

    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || typeof MediaRecorder === "undefined") {
      recBtn.disabled = true;
      setStatus("error", "Browser microphone recording is unavailable. You can type your answer below.");
    } else {
      recBtn.addEventListener("click", async () => {
        if (recording && recorder && recorder.state === "recording") {
          recorder.stop();
          return;
        }
        try {
          stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        } catch (err) {
          setStatus("error", "Microphone access denied or unavailable. Please allow mic permission.");
          return;
        }

        const mimeCandidates = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/mp4"];
        const chosenMime = mimeCandidates.find((m) => MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(m)) || "";
        const ext = chosenMime.includes("mp4") ? ".m4a" : chosenMime.includes("ogg") ? ".ogg" : ".webm";
        chunks = [];
        recorder = chosenMime ? new MediaRecorder(stream, { mimeType: chosenMime }) : new MediaRecorder(stream);

        recorder.addEventListener("dataavailable", (e) => {
          if (e.data && e.data.size > 0) chunks.push(e.data);
        });

        recorder.addEventListener("stop", async () => {
          const secs = Math.max(0.5, (Date.now() - startTime) / 1000);
          recording = false;
          cleanup();

          const blob = new Blob(chunks, { type: recorder.mimeType || chosenMime || "audio/webm" });
          chunks = [];
          if (blob.size === 0) {
            recBtn.classList.remove("recording");
            recBtn.innerHTML = idleHtml;
            setStatus("error", "No audio captured. Please try again.");
            return;
          }
          if (intDuration) intDuration.value = secs.toFixed(1);
          if (recPreview) {
            recPreview.src = URL.createObjectURL(blob);
            recPreview.hidden = false;
          }

          recBtn.disabled = true;
          recBtn.classList.remove("recording");
          recBtn.innerHTML = `<span class="btn-spinner btn-spinner-sm"></span><span>Transcribing...</span>`;
          setStatus("processing", "Transcribing your interview answer with Sarvam Saaras...");

          const fd = new FormData();
          fd.append("audio", blob, `interview${ext}`);
          try {
            const res = await fetch(recBtn.dataset.endpoint, {
              method: "POST",
              headers: { "X-CSRFToken": csrfToken },
              cache: "no-store",
              body: fd,
            });
            const data = await res.json();
            if (!res.ok || !data.transcript) throw new Error(data.error || "Transcription failed.");
            if (intAnswerInput) {
              const cur = intAnswerInput.value.trim();
              intAnswerInput.value = cur ? `${cur} ${data.transcript}` : data.transcript;
              intAnswerInput.dispatchEvent(new Event("input"));
              intAnswerInput.focus();
            }
            if (intAudioFilename && data.audio_filename) intAudioFilename.value = data.audio_filename;
            setStatus("success", "Transcript ready! Edit if needed, then click Submit & Evaluate Answer.");
          } catch (err) {
            setStatus("error", err instanceof Error ? err.message : "Could not transcribe audio.");
          } finally {
            recBtn.disabled = false;
            recBtn.innerHTML = idleHtml;
          }
        });

        recorder.start();
        recording = true;
        startTime = Date.now();
        recBtn.classList.add("recording");
        recBtn.innerHTML = `<span>Stop Recording</span>`;
        setStatus("recording", "Recording... click Stop Recording when done.");
        timer = setInterval(() => {
          const el = (Date.now() - startTime) / 1000;
          if (recTimer) recTimer.textContent = `00:${String(Math.min(30, Math.floor(el))).padStart(2, "0")} / 00:30`;
          if (el >= MAX_SECONDS && recorder && recorder.state === "recording") recorder.stop();
        }, 250);
      });
    }
  }

  // 4. Separate Interview Progress Charts (Chart.js)
  const intProgEl = document.getElementById("int-progress-data");
  if (intProgEl && typeof Chart !== "undefined") {
    let data = null;
    try { data = JSON.parse(intProgEl.textContent); } catch (e) { data = null; }
    if (data) {
      const grid = "rgba(148, 163, 184, 0.12)";
      const ticks = "#94a3b8";

      const trendEl = document.getElementById("intTrendChart");
      if (trendEl && data.score_trend && data.score_trend.length > 0) {
        new Chart(trendEl.getContext("2d"), {
          type: "line",
          data: {
            labels: data.score_trend.map((p) => p.label),
            datasets: [{
              label: "Overall Score",
              data: data.score_trend.map((p) => p.score),
              borderColor: "#22d3ee",
              backgroundColor: "rgba(34, 211, 238, 0.16)",
              borderWidth: 2.6,
              fill: true,
              tension: 0.35,
            }],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            scales: {
              y: { min: 0, max: 10, ticks: { color: ticks }, grid: { color: grid } },
              x: { ticks: { color: ticks }, grid: { display: false } },
            },
            plugins: { legend: { display: false } },
          },
        });
      }

      const typeEl = document.getElementById("intTypeChart");
      if (typeEl) {
        new Chart(typeEl.getContext("2d"), {
          type: "bar",
          data: {
            labels: ["HR", "Technical", "Coding", "Managerial"],
            datasets: [{
              label: "Avg Score",
              data: [data.hr_avg ?? 0, data.technical_avg ?? 0, data.coding_avg ?? 0, data.managerial_avg ?? 0],
              backgroundColor: ["#a855f7", "#22d3ee", "#10b981", "#6366f1"],
              borderRadius: 10,
              maxBarThickness: 48,
            }],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            scales: {
              y: { min: 0, max: 10, ticks: { color: ticks }, grid: { color: grid } },
              x: { ticks: { color: ticks }, grid: { display: false } },
            },
            plugins: { legend: { display: false } },
          },
        });
      }

      const radarEl = document.getElementById("intRadarChart");
      if (radarEl && data.criteria_summary) {
        new Chart(radarEl.getContext("2d"), {
          type: "radar",
          data: {
            labels: data.criteria_summary.map((c) => c.label),
            datasets: [{
              label: "Avg Score",
              data: data.criteria_summary.map((c) => c.avg_score ?? 0),
              borderColor: "#a855f7",
              backgroundColor: "rgba(168, 85, 247, 0.22)",
              borderWidth: 2,
            }],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            scales: {
              r: {
                min: 0, max: 10,
                ticks: { stepSize: 2, color: ticks, backdropColor: "transparent" },
                grid: { color: grid },
                angleLines: { color: grid },
                pointLabels: { color: "#e2e8f0", font: { size: 11 } },
              },
            },
            plugins: { legend: { display: false } },
          },
        });
      }
    }
  }

  // 5. Independent Interview Notification Mark-All-Read
  const intMarkAll = document.getElementById("int-mark-all-btn");
  if (intMarkAll) {
    intMarkAll.addEventListener("click", async () => {
      const res = await fetch("/interview/api/notifications/read-all", {
        method: "POST",
        headers: { "X-CSRFToken": csrfToken },
      });
      if (res.ok) {
        document.querySelectorAll("#int-notif-list .notif-unread").forEach((el) => el.classList.remove("notif-unread"));
        const badge = document.getElementById("int-notif-badge");
        if (badge) { badge.textContent = "0"; badge.hidden = true; }
      }
    });
  }
});
