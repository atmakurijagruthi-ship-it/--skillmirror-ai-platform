/**
 * SkillMirror — Frontend Interactions (Stage 1)
 * Handles only UI polish: navbar scroll state, mobile navigation menu,
 * and scroll-reveal animations. No API keys or simulated AI logic live here.
 */

document.addEventListener("DOMContentLoaded", () => {
  const csrfToken =
    document.querySelector('meta[name="csrf-token"]')?.getAttribute("content") || "";
  const navbar = document.getElementById("navbar");
  const navToggle = document.getElementById("nav-toggle");
  const navLinks = document.getElementById("nav-links");

  // 1. Add subtle glass background to the navbar after scrolling.
  const updateNavbarState = () => {
    if (!navbar) return;
    navbar.classList.toggle("scrolled", window.scrollY > 18);
  };
  updateNavbarState();
  window.addEventListener("scroll", updateNavbarState, { passive: true });

  // 2. Toggle the responsive mobile navigation menu.
  if (navToggle && navLinks) {
    const closeMenu = () => {
      navLinks.classList.remove("open");
      navToggle.classList.remove("open");
      navToggle.setAttribute("aria-expanded", "false");
    };

    navToggle.addEventListener("click", () => {
      const isOpen = navLinks.classList.toggle("open");
      navToggle.classList.toggle("open", isOpen);
      navToggle.setAttribute("aria-expanded", String(isOpen));
    });

    navLinks.querySelectorAll("a").forEach((link) => {
      link.addEventListener("click", closeMenu);
    });

    document.addEventListener("click", (event) => {
      if (!navLinks.contains(event.target) && !navToggle.contains(event.target)) {
        closeMenu();
      }
    });
  }

  // 3. Smooth scroll-reveal animations for cards and section headers.
  const revealElements = document.querySelectorAll(".reveal");
  if ("IntersectionObserver" in window && revealElements.length > 0) {
    const observer = new IntersectionObserver(
      (entries, obs) => {
        entries.forEach((entry) => {
          if (entry.isIntersecting) {
            entry.target.classList.add("visible");
            obs.unobserve(entry.target);
          }
        });
      },
      { threshold: 0.14 }
    );

    revealElements.forEach((el) => observer.observe(el));
  } else {
    // Graceful fallback for older browsers.
    revealElements.forEach((el) => el.classList.add("visible"));
  }

  // 4. Factual word counter for the practice answer textarea.
  const answerInput = document.getElementById("answer-input");
  const wordCounter = document.getElementById("word-counter");
  if (answerInput && wordCounter) {
    const updateWordCount = () => {
      const trimmed = answerInput.value.trim();
      const count = trimmed ? trimmed.split(/\s+/).length : 0;
      wordCounter.textContent = count === 1 ? "1 word" : `${count} words`;
    };
    updateWordCount();
    answerInput.addEventListener("input", updateWordCount);
  }

  // 5. Show a real loading state while Sarvam AI evaluates the submitted answer.
  document.querySelectorAll(".practice-form, .retry-form").forEach((form) => {
    form.addEventListener("submit", () => {
      if (answerInput && form.classList.contains("practice-form") && !answerInput.value.trim()) {
        return;
      }
      const btn = form.querySelector("button[type='submit']");
      if (!btn || btn.disabled) return;
      btn.disabled = true;
      btn.innerHTML = `<span class="btn-spinner" aria-hidden="true"></span><span>Evaluating with Sarvam AI...</span>`;
    });
  });

  // 6. Dynamically request a new track-relevant question from Sarvam AI.
  const nextQuestionBtn = document.getElementById("next-question-btn");
  const questionTextEl = document.getElementById("question-text");
  const questionInputEl = document.getElementById("question-input");
  const questionErrorEl = document.getElementById("question-error");

  if (nextQuestionBtn && questionTextEl) {
    const seenQuestions = [];
    const initialQuestion = questionTextEl.textContent.trim();
    if (initialQuestion) {
      seenQuestions.push(initialQuestion);
    }

    const defaultBtnHtml = nextQuestionBtn.innerHTML;

    nextQuestionBtn.addEventListener("click", async () => {
      const endpoint = nextQuestionBtn.dataset.endpoint;
      if (!endpoint || nextQuestionBtn.disabled) return;

      nextQuestionBtn.disabled = true;
      nextQuestionBtn.innerHTML = `<span class="btn-spinner btn-spinner-sm" aria-hidden="true"></span><span>Generating...</span>`;
      questionTextEl.classList.add("updating");
      if (questionErrorEl) {
        questionErrorEl.hidden = true;
        questionErrorEl.textContent = "";
      }

      try {
        const response = await fetch(endpoint, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken },
          cache: "no-store",
          body: JSON.stringify({ previous_questions: seenQuestions.slice(-12) }),
        });

        const data = await response.json();
        if (!response.ok || !data.question) {
          throw new Error(data.error || "Could not generate a new question. Please try again.");
        }

        const newQuestion = String(data.question).trim();
        questionTextEl.textContent = newQuestion;
        if (questionInputEl) {
          questionInputEl.value = newQuestion;
        }
        if (!seenQuestions.includes(newQuestion)) {
          seenQuestions.push(newQuestion);
        }
      } catch (err) {
        if (questionErrorEl) {
          questionErrorEl.textContent =
            err instanceof Error ? err.message : "Could not generate a new question right now.";
          questionErrorEl.hidden = false;
        }
      } finally {
        questionTextEl.classList.remove("updating");
        nextQuestionBtn.disabled = false;
        nextQuestionBtn.innerHTML = defaultBtnHtml;
      }
    });
  }

  // 7. Voice-Based Practice Recorder (English Speaking Practice -> Sarvam Saaras STT)
  const recordBtn = document.getElementById("record-btn");
  const recordTimer = document.getElementById("record-timer");
  const voiceStatus = document.getElementById("voice-status");
  const voiceStatusText = document.getElementById("voice-status-text");
  const voicePreview = document.getElementById("voice-preview");
  const audioFilenameInput = document.getElementById("audio-filename-input");
  const durationSecondsInput = document.getElementById("duration-seconds-input");

  if (recordBtn && voiceStatus && voiceStatusText) {
    const MAX_SECONDS = 29; // Stay safely within Sarvam REST STT's 30-second limit.
    const idleBtnHtml = recordBtn.innerHTML;
    const stopBtnHtml = `
      <svg class="stop-icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
        <rect x="6" y="6" width="12" height="12" rx="2.5" />
      </svg>
      <span class="record-btn-label">Stop Recording</span>
    `;

    let mediaRecorder = null;
    let mediaStream = null;
    let audioChunks = [];
    let timerInterval = null;
    let startTime = 0;
    let isRecording = false;
    let previewObjectUrl = null;

    const formatTime = (totalSeconds) => {
      const clamped = Math.max(0, Math.min(30, Math.floor(totalSeconds)));
      return `00:${String(clamped).padStart(2, "0")} / 00:30`;
    };

    const setVoiceStatus = (state, message) => {
      voiceStatus.className = `voice-status status-${state}`;
      voiceStatusText.textContent = message;
    };

    const releaseStream = () => {
      if (timerInterval) {
        clearInterval(timerInterval);
        timerInterval = null;
      }
      if (mediaStream) {
        mediaStream.getTracks().forEach((track) => track.stop());
        mediaStream = null;
      }
    };

    const pickSupportedMime = () => {
      if (typeof MediaRecorder === "undefined" || !MediaRecorder.isTypeSupported) {
        return { mimeType: "", ext: ".webm" };
      }
      const candidates = [
        { mimeType: "audio/webm;codecs=opus", ext: ".webm" },
        { mimeType: "audio/webm", ext: ".webm" },
        { mimeType: "audio/ogg;codecs=opus", ext: ".ogg" },
        { mimeType: "audio/mp4", ext: ".m4a" },
      ];
      return candidates.find((c) => MediaRecorder.isTypeSupported(c.mimeType)) || { mimeType: "", ext: ".webm" };
    };

    const transcribeBlob = async (blob, ext) => {
      const endpoint = recordBtn.dataset.endpoint;
      if (!endpoint) return;

      recordBtn.disabled = true;
      recordBtn.classList.remove("recording");
      recordBtn.setAttribute("aria-pressed", "false");
      recordBtn.innerHTML = `<span class="btn-spinner btn-spinner-sm" aria-hidden="true"></span><span>Transcribing...</span>`;
      setVoiceStatus("processing", "Transcribing your voice with Sarvam AI Saaras...");

      const formData = new FormData();
      formData.append("audio", blob, `recording${ext}`);

      try {
        const response = await fetch(endpoint, {
          method: "POST",
          headers: { "X-CSRFToken": csrfToken },
          cache: "no-store",
          body: formData,
        });

        const data = await response.json();
        if (!response.ok || !data.transcript) {
          throw new Error(data.error || "Could not transcribe your recording. Please try again.");
        }

        const transcript = String(data.transcript).trim();
        if (answerInput) {
          const existing = answerInput.value.trim();
          answerInput.value = existing ? `${existing} ${transcript}` : transcript;
          answerInput.dispatchEvent(new Event("input"));
          answerInput.focus();
        }
        if (audioFilenameInput && data.audio_filename) {
          audioFilenameInput.value = data.audio_filename;
        }
        setVoiceStatus(
          "success",
          "Transcript ready! Review or edit your answer below, then click Submit Answer."
        );
      } catch (err) {
        const msg =
          err instanceof Error
            ? err.message
            : "Transcription failed. Please try recording again or type your answer.";
        setVoiceStatus("error", msg);
      } finally {
        recordBtn.disabled = false;
        recordBtn.innerHTML = idleBtnHtml;
      }
    };

    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || typeof MediaRecorder === "undefined") {
      recordBtn.disabled = true;
      setVoiceStatus(
        "error",
        "Voice recording is not supported in this browser. You can still type your answer below."
      );
    } else {
      recordBtn.addEventListener("click", async () => {
        if (isRecording && mediaRecorder && mediaRecorder.state === "recording") {
          mediaRecorder.stop();
          return;
        }

        try {
          mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true });
        } catch (err) {
          const denied = err && (err.name === "NotAllowedError" || err.name === "PermissionDeniedError");
          const missing = err && (err.name === "NotFoundError" || err.name === "DevicesNotFoundError");
          if (denied) {
            setVoiceStatus(
              "error",
              "Microphone permission was denied. Please allow microphone access in your browser and try again."
            );
          } else if (missing) {
            setVoiceStatus(
              "error",
              "No microphone was detected. Please connect a microphone or type your answer below."
            );
          } else {
            setVoiceStatus("error", "Could not access the microphone. Please check your device settings.");
          }
          return;
        }

        const chosen = pickSupportedMime();
        audioChunks = [];
        try {
          mediaRecorder = chosen.mimeType
            ? new MediaRecorder(mediaStream, { mimeType: chosen.mimeType })
            : new MediaRecorder(mediaStream);
        } catch (err) {
          releaseStream();
          setVoiceStatus("error", "Unable to start audio recording in this browser.");
          return;
        }

        mediaRecorder.addEventListener("dataavailable", (event) => {
          if (event.data && event.data.size > 0) {
            audioChunks.push(event.data);
          }
        });

        mediaRecorder.addEventListener("stop", async () => {
          const recordedSeconds = Math.max(0.5, (Date.now() - startTime) / 1000);
          isRecording = false;
          releaseStream();

          const mimeType = (mediaRecorder && mediaRecorder.mimeType) || chosen.mimeType || "audio/webm";
          const audioBlob = new Blob(audioChunks, { type: mimeType });
          audioChunks = [];

          if (audioBlob.size === 0) {
            recordBtn.classList.remove("recording");
            recordBtn.setAttribute("aria-pressed", "false");
            recordBtn.innerHTML = idleBtnHtml;
            setVoiceStatus("error", "No audio was captured. Please try recording again.");
            return;
          }

          if (durationSecondsInput) {
            durationSecondsInput.value = recordedSeconds.toFixed(1);
          }

          if (voicePreview) {
            if (previewObjectUrl) {
              URL.revokeObjectURL(previewObjectUrl);
            }
            previewObjectUrl = URL.createObjectURL(audioBlob);
            voicePreview.src = previewObjectUrl;
            voicePreview.hidden = false;
          }

          await transcribeBlob(audioBlob, chosen.ext);
        });

        mediaRecorder.start();
        isRecording = true;
        startTime = Date.now();
        recordBtn.classList.add("recording");
        recordBtn.setAttribute("aria-pressed", "true");
        recordBtn.innerHTML = stopBtnHtml;
        if (recordTimer) {
          recordTimer.textContent = formatTime(0);
        }
        setVoiceStatus("recording", "Recording... speak clearly, then click Stop Recording when finished.");

        timerInterval = setInterval(() => {
          const elapsed = (Date.now() - startTime) / 1000;
          if (recordTimer) {
            recordTimer.textContent = formatTime(elapsed);
          }
          if (elapsed >= MAX_SECONDS && mediaRecorder && mediaRecorder.state === "recording") {
            mediaRecorder.stop();
          }
        }, 250);
      });
    }
  }

  // 8. Progress Dashboard: Sidebar Navigation, History Filters & Chart.js Analytics
  const sidebar = document.getElementById("saas-sidebar");
  const sidebarOpenBtn = document.getElementById("sidebar-open-btn");
  const sidebarCloseBtn = document.getElementById("sidebar-close");
  const sidebarBackdrop = document.getElementById("sidebar-backdrop");

  if (sidebar) {
    const openSidebar = () => {
      sidebar.classList.add("open");
      if (sidebarBackdrop) sidebarBackdrop.hidden = false;
      document.body.classList.add("no-scroll");
    };
    const closeSidebar = () => {
      sidebar.classList.remove("open");
      if (sidebarBackdrop) sidebarBackdrop.hidden = true;
      document.body.classList.remove("no-scroll");
    };

    if (sidebarOpenBtn) sidebarOpenBtn.addEventListener("click", openSidebar);
    if (sidebarCloseBtn) sidebarCloseBtn.addEventListener("click", closeSidebar);
    if (sidebarBackdrop) sidebarBackdrop.addEventListener("click", closeSidebar);
    sidebar.querySelectorAll("a[href^='#']").forEach((link) => {
      link.addEventListener("click", () => {
        sidebar.querySelectorAll(".sidebar-link").forEach((l) => l.classList.remove("active"));
        link.classList.add("active");
        closeSidebar();
      });
    });
  }

  // History filter pills & live search
  const historyTable = document.getElementById("history-table");
  const historySearch = document.getElementById("history-search");
  const historyNoMatch = document.getElementById("history-no-match");
  const filterPills = document.querySelectorAll(".filter-pill");

  if (historyTable) {
    let activeFilter = "all";
    const rows = Array.from(historyTable.querySelectorAll("tbody tr"));

    const applyHistoryFilters = () => {
      const query = historySearch ? historySearch.value.trim().toLowerCase() : "";
      let visibleCount = 0;

      rows.forEach((row) => {
        const mode = row.dataset.mode || "";
        const haystack = row.dataset.search || "";
        const matchesMode = activeFilter === "all" || mode === activeFilter;
        const matchesQuery = !query || haystack.includes(query);
        const show = matchesMode && matchesQuery;
        row.hidden = !show;
        if (show) visibleCount += 1;
      });

      if (historyNoMatch) {
        historyNoMatch.hidden = visibleCount > 0;
      }
    };

    filterPills.forEach((pill) => {
      pill.addEventListener("click", () => {
        filterPills.forEach((p) => p.classList.remove("active"));
        pill.classList.add("active");
        activeFilter = pill.dataset.filter || "all";
        applyHistoryFilters();
      });
    });

    if (historySearch) {
      historySearch.addEventListener("input", applyHistoryFilters);
    }
  }

  // Render Chart.js analytics from real SQLite data JSON
  const progressDataEl = document.getElementById("progress-data");
  if (progressDataEl && typeof Chart !== "undefined") {
    let progressData = null;
    try {
      progressData = JSON.parse(progressDataEl.textContent);
    } catch (err) {
      progressData = null;
    }

    if (progressData) {
      const gridColor = "rgba(148, 163, 184, 0.12)";
      const tickColor = "#94a3b8";
      const commonTooltip = {
        backgroundColor: "rgba(15, 23, 42, 0.94)",
        borderColor: "rgba(129, 140, 248, 0.35)",
        borderWidth: 1,
        titleColor: "#f8fafc",
        bodyColor: "#cbd5e1",
        padding: 10,
        cornerRadius: 10,
      };

      Chart.defaults.font.family = '"Inter", system-ui, sans-serif';
      Chart.defaults.color = tickColor;

      // 1. Average Score Over Time (Line / Area)
      const trendCanvas = document.getElementById("scoreTrendChart");
      if (trendCanvas && Array.isArray(progressData.score_over_time) && progressData.score_over_time.length > 0) {
        const ctx = trendCanvas.getContext("2d");
        const gradient = ctx.createLinearGradient(0, 0, 0, 260);
        gradient.addColorStop(0, "rgba(34, 211, 238, 0.34)");
        gradient.addColorStop(1, "rgba(99, 102, 241, 0.02)");

        new Chart(ctx, {
          type: "line",
          data: {
            labels: progressData.score_over_time.map((p) => p.label),
            datasets: [
              {
                label: "Average Score",
                data: progressData.score_over_time.map((p) => p.score),
                borderColor: "#22d3ee",
                backgroundColor: gradient,
                borderWidth: 2.8,
                pointBackgroundColor: "#6366f1",
                pointBorderColor: "#f8fafc",
                pointBorderWidth: 2,
                pointRadius: 5,
                pointHoverRadius: 7,
                fill: true,
                tension: 0.35,
              },
            ],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            scales: {
              y: {
                min: 0,
                max: 10,
                ticks: { stepSize: 2, color: tickColor },
                grid: { color: gridColor },
              },
              x: {
                ticks: { color: tickColor },
                grid: { display: false },
              },
            },
            plugins: {
              legend: { display: false },
              tooltip: {
                ...commonTooltip,
                callbacks: {
                  afterLabel: (context) => {
                    const pt = progressData.score_over_time[context.dataIndex];
                    return pt ? `Mode: ${pt.mode} · ${pt.track}` : "";
                  },
                },
              },
            },
          },
        });
      }

      // 2. Typing vs. Voice Practice (Grouped Bar: Session Count & Avg Score)
      const modeCanvas = document.getElementById("modeComparisonChart");
      if (modeCanvas && progressData.mode_comparison) {
        const typing = progressData.mode_comparison.typing || { count: 0, avg_score: null };
        const voice = progressData.mode_comparison.voice || { count: 0, avg_score: null };

        new Chart(modeCanvas.getContext("2d"), {
          type: "bar",
          data: {
            labels: ["Typing", "Voice"],
            datasets: [
              {
                label: "Sessions",
                data: [typing.count, voice.count],
                backgroundColor: ["rgba(99, 102, 241, 0.78)", "rgba(34, 211, 238, 0.78)"],
                borderRadius: 10,
                maxBarThickness: 54,
              },
              {
                label: "Avg Score (/10)",
                data: [typing.avg_score ?? 0, voice.avg_score ?? 0],
                backgroundColor: ["rgba(168, 85, 247, 0.65)", "rgba(52, 211, 153, 0.72)"],
                borderRadius: 10,
                maxBarThickness: 54,
              },
            ],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            scales: {
              y: {
                beginAtZero: true,
                ticks: { color: tickColor, precision: 0 },
                grid: { color: gridColor },
              },
              x: {
                ticks: { color: tickColor },
                grid: { display: false },
              },
            },
            plugins: {
              legend: {
                position: "bottom",
                labels: { color: tickColor, boxWidth: 12, usePointStyle: true },
              },
              tooltip: commonTooltip,
            },
          },
        });
      }

      // 3. Weekly Performance (Last 7 Days Bar Chart)
      const weeklyCanvas = document.getElementById("weeklyChart");
      if (weeklyCanvas && Array.isArray(progressData.weekly_performance)) {
        new Chart(weeklyCanvas.getContext("2d"), {
          type: "bar",
          data: {
            labels: progressData.weekly_performance.map((d) => d.label),
            datasets: [
              {
                label: "Sessions",
                data: progressData.weekly_performance.map((d) => d.sessions),
                backgroundColor: "rgba(129, 140, 248, 0.8)",
                hoverBackgroundColor: "#22d3ee",
                borderRadius: 8,
                maxBarThickness: 38,
              },
            ],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            scales: {
              y: {
                beginAtZero: true,
                ticks: { color: tickColor, stepSize: 1, precision: 0 },
                grid: { color: gridColor },
              },
              x: {
                ticks: { color: tickColor },
                grid: { display: false },
              },
            },
            plugins: {
              legend: { display: false },
              tooltip: {
                ...commonTooltip,
                callbacks: {
                  title: (items) => {
                    const entry = progressData.weekly_performance[items[0].dataIndex];
                    return entry ? `${entry.label} · ${entry.full_label}` : "";
                  },
                  afterLabel: (context) => {
                    const entry = progressData.weekly_performance[context.dataIndex];
                    return entry && entry.avg_score !== null
                      ? `Avg Score: ${entry.avg_score}/10`
                      : "No scored evaluations";
                  },
                },
              },
            },
          },
        });
      }

      // 4. Skill Analysis Radar Chart
      const radarCanvas = document.getElementById("skillRadarChart");
      if (radarCanvas && Array.isArray(progressData.skills) && progressData.evaluated_sessions > 0) {
        new Chart(radarCanvas.getContext("2d"), {
          type: "radar",
          data: {
            labels: progressData.skills.map((s) => s.label),
            datasets: [
              {
                label: "Avg Skill Score",
                data: progressData.skills.map((s) => s.avg_score ?? 0),
                borderColor: "#22d3ee",
                backgroundColor: "rgba(99, 102, 241, 0.24)",
                borderWidth: 2.2,
                pointBackgroundColor: "#a855f7",
                pointBorderColor: "#f8fafc",
                pointRadius: 4,
              },
            ],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            scales: {
              r: {
                min: 0,
                max: 10,
                ticks: {
                  stepSize: 2,
                  color: tickColor,
                  backdropColor: "transparent",
                },
                grid: { color: gridColor },
                angleLines: { color: gridColor },
                pointLabels: { color: "#e2e8f0", font: { size: 12, weight: "600" } },
              },
            },
            plugins: {
              legend: { display: false },
              tooltip: commonTooltip,
            },
          },
        });
      }
    }
  }

  // 9. My Growth Journey: Plan Loading State, Timeline Stepper & In-App Notifications
  document.querySelectorAll(".generate-plan-form").forEach((form) => {
    form.addEventListener("submit", () => {
      const btn = form.querySelector("button[type='submit']");
      if (!btn || btn.disabled) return;
      btn.disabled = true;
      btn.innerHTML = `<span class="btn-spinner" aria-hidden="true"></span><span>Generating 7-Day Plan...</span>`;
    });
  });

  document.querySelectorAll(".timeline-stepper .step-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      const targetId = pill.dataset.dayTarget;
      const targetCard = targetId ? document.getElementById(targetId) : null;
      if (targetCard) {
        document.querySelectorAll(".day-card").forEach((c) => c.classList.remove("day-highlight"));
        targetCard.classList.add("day-highlight");
        setTimeout(() => targetCard.classList.remove("day-highlight"), 1800);
      }
    });
  });

  const notifCenter = document.getElementById("notif-center");
  const notifList = document.getElementById("notif-list");
  const notifBellBadge = document.getElementById("notif-bell-badge");
  const markAllReadBtn = document.getElementById("mark-all-read-btn");

  const updateBadge = (count) => {
    if (!notifBellBadge) return;
    notifBellBadge.textContent = String(count);
    notifBellBadge.hidden = count <= 0;
  };

  const escapeHtml = (value) =>
    String(value || "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");

  const bindReadButtons = () => {
    if (!notifList) return;
    notifList.querySelectorAll(".notif-mark-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.dataset.id;
        if (!id) return;
        const res = await fetch(`/api/notifications/${encodeURIComponent(id)}/read`, {
          method: "POST",
          headers: { "X-CSRFToken": csrfToken },
        });
        if (res.ok) {
          const item = btn.closest(".notif-item");
          if (item) item.classList.remove("notif-unread");
          btn.remove();
          const remaining = notifList.querySelectorAll(".notif-unread").length;
          updateBadge(remaining);
        }
      });
    });
  };

  if (notifCenter && notifList) {
    bindReadButtons();

    if (markAllReadBtn) {
      markAllReadBtn.addEventListener("click", async () => {
        const res = await fetch("/api/notifications/read-all", {
          method: "POST",
          headers: { "X-CSRFToken": csrfToken },
        });
        if (res.ok) {
          notifList.querySelectorAll(".notif-unread").forEach((el) => el.classList.remove("notif-unread"));
          notifList.querySelectorAll(".notif-mark-btn").forEach((btn) => btn.remove());
          updateBadge(0);
        }
      });
    }

    // Periodically sync reminder notifications while the page is open (duplicate-proof server-side).
    const notifApiUrl = notifCenter.dataset.api;
    if (notifApiUrl) {
      setInterval(async () => {
        try {
          const res = await fetch(notifApiUrl, { cache: "no-store" });
          if (!res.ok) return;
          const data = await res.json();
          updateBadge(data.unread_count || 0);
          if (Array.isArray(data.notifications) && data.notifications.length > 0) {
            notifList.innerHTML = data.notifications
              .map(
                (n) => `
                  <div class="notif-item notif-${escapeHtml(n.type)} ${n.is_read ? "" : "notif-unread"}" data-notif-id="${escapeHtml(n.id)}">
                    <div class="notif-item-head">
                      <strong>${escapeHtml(n.title)}</strong>
                      <span class="notif-time">${escapeHtml(n.time_label)}</span>
                    </div>
                    <p>${escapeHtml(n.message)}</p>
                    ${n.is_read ? "" : `<button type="button" class="notif-mark-btn" data-id="${escapeHtml(n.id)}">Mark read</button>`}
                  </div>`
              )
              .join("");
            bindReadButtons();
          }
        } catch (err) {
          // Silent background sync failure; next interval retries cleanly.
        }
      }, 60000);
    }
  }

  // 10. Password visibility toggle (eye / eye-slash) on Login & Sign-up fields
  document.querySelectorAll(".password-toggle-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const targetId = btn.dataset.target;
      const input = targetId ? document.getElementById(targetId) : null;
      if (!input) return;

      const show = input.type === "password";
      input.type = show ? "text" : "password";
      btn.setAttribute("aria-pressed", String(show));
      const baseLabel = targetId === "confirm_password" ? "confirm password" : "password";
      const label = show ? `Hide ${baseLabel}` : `Show ${baseLabel}`;
      btn.setAttribute("aria-label", label);
      btn.setAttribute("title", label);

      const eyeIcon = btn.querySelector(".icon-eye");
      const eyeOffIcon = btn.querySelector(".icon-eye-off");
      if (eyeIcon) eyeIcon.hidden = show;
      if (eyeOffIcon) eyeOffIcon.hidden = !show;
    });
  });

  // 11. Achievements filter pills (All, Unlocked, Locked, Category)
  const achGrid = document.getElementById("ach-grid");
  const achFilters = document.querySelectorAll(".ach-filter");
  if (achGrid && achFilters.length > 0) {
    const cards = Array.from(achGrid.querySelectorAll(".badge-card"));
    achFilters.forEach((pill) => {
      pill.addEventListener("click", () => {
        achFilters.forEach((p) => p.classList.remove("active"));
        pill.classList.add("active");
        const filter = pill.dataset.filter || "all";
        cards.forEach((card) => {
          const state = card.dataset.state || "";
          const cat = card.dataset.cat || "";
          const show =
            filter === "all" ||
            filter === state ||
            filter === cat;
          card.hidden = !show;
        });
      });
    });
  }

  // 12. Live password strength meter on Reset Password page
  const newPwInput = document.getElementById("new_password");
  const pwStrengthFill = document.getElementById("pw-strength-fill");
  const pwStrengthLabel = document.getElementById("pw-strength-label");
  if (newPwInput && pwStrengthFill && pwStrengthLabel) {
    const updatePwStrength = () => {
      const val = newPwInput.value || "";
      if (!val) {
        pwStrengthFill.style.width = "0%";
        pwStrengthFill.className = "";
        pwStrengthLabel.textContent = "Password strength";
        pwStrengthLabel.className = "pw-strength-label";
        return;
      }
      let score = 0;
      if (val.length >= 8) score += 1;
      if (/[A-Z]/.test(val)) score += 1;
      if (/[a-z]/.test(val)) score += 1;
      if (/\d/.test(val)) score += 1;
      if (/[^A-Za-z0-9]/.test(val)) score += 1;

      const levels = [
        { pct: "20%", cls: "pw-weak", text: "Weak — add length, cases, numbers & symbols" },
        { pct: "25%", cls: "pw-weak", text: "Weak — add length, cases, numbers & symbols" },
        { pct: "45%", cls: "pw-fair", text: "Fair — include uppercase, lowercase, number & symbol" },
        { pct: "65%", cls: "pw-good", text: "Good — almost there" },
        { pct: "85%", cls: "pw-good", text: "Strong — add one more requirement" },
        { pct: "100%", cls: "pw-strong", text: "Strong password" },
      ];
      const level = levels[score];
      pwStrengthFill.style.width = level.pct;
      pwStrengthFill.className = level.cls;
      pwStrengthLabel.textContent = level.text;
      pwStrengthLabel.className = `pw-strength-label ${level.cls}`;
    };
    newPwInput.addEventListener("input", updatePwStrength);
    updatePwStrength();
  }
});
