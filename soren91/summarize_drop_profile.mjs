#!/usr/bin/env node
/** Read-only report of complete SENT-to-SENT intervals, never acceptance rate. */
import { readFileSync, statSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { CAPTURE_PROFILE_STAGES, DROP_PROFILE_STAGES } from './loop_metrics.mjs';

const CALLS = DROP_PROFILE_STAGES.filter(s => !['overlap', 'unattributed'].includes(s));
const REASONS = ['unknown-current', 'uncalibrated', 'invalid-board', 'confirm-frame',
  'preview-changed', 'board-moving', 'stable', 'stable-slow-advance', 'non-move', 'other'];
const QUEUE_TRANSITIONS = ['advanced', 'same', 'unknown'];
const OBSERVATION_CAPTURE_CAPACITY = 16;
const CAPTURE_ACCOUNTING_TOLERANCE_MS = 2;
const nonnegative = value => typeof value === 'number' && Number.isFinite(value) && value >= 0;
const integer = value => Number.isSafeInteger(value) && value >= 0;
const sum = values => values.reduce((a, b) => a + b, 0);
const round = value => Math.round(value * 1000) / 1000;
function stats(values) {
  if (!values.length) return { mean: null, p50: null, p95: null, max: null };
  const sorted = [...values].sort((a, b) => a - b);
  const p = value => sorted[Math.ceil(sorted.length * value) - 1];
  return { mean: round(sum(values) / values.length), p50: round(p(0.5)),
    p95: round(p(0.95)), max: round(sorted.at(-1)) };
}
function numericMap(value, names, check) {
  if (!value || names.some(key => !check(value[key]))) throw new Error('invalid-profile-record');
  return Object.fromEntries(names.map(key => [key, value[key]]));
}
function cleanDropAcceptance(value, observations) {
  if (value === undefined) return undefined;
  if (!value || typeof value !== 'object' || typeof value.confirmed !== 'boolean'
      || !integer(value.observations)) throw new Error('invalid-profile-record');
  const transitionCounts = numericMap(value.transitionCounts, QUEUE_TRANSITIONS, integer);
  if (value.observations !== observations
      || sum(Object.values(transitionCounts)) !== value.observations) throw new Error('invalid-profile-record');
  const nullable = [value.confirmLatencyMs, value.confirmObservation, value.confirmReason];
  if (value.confirmed) {
    if (!nonnegative(value.confirmLatencyMs)
        || !integer(value.confirmObservation) || value.confirmObservation === 0
        || value.confirmObservation > value.observations
        || !REASONS.includes(value.confirmReason)) throw new Error('invalid-profile-record');
  } else if (nullable.some(item => item !== null)) {
    throw new Error('invalid-profile-record');
  }
  return {
    confirmed: value.confirmed,
    confirmLatencyMs: value.confirmLatencyMs,
    confirmObservation: value.confirmObservation,
    confirmReason: value.confirmReason,
    observations: value.observations,
    transitionCounts,
  };
}
function cleanCaptureStageMs(value) {
  if (value === undefined) return undefined;
  return numericMap(value, CAPTURE_PROFILE_STAGES, nonnegative);
}
function cleanObservationCaptureEvidence(record) {
  const value = record.observationCaptureRecords;
  const dropped = record.observationCaptureDropped;
  if (value === undefined) {
    if (dropped !== undefined) throw new Error('invalid-profile-record');
    return undefined;
  }
  if (!Array.isArray(value) || value.length > OBSERVATION_CAPTURE_CAPACITY
      || !integer(dropped) || (dropped > 0 && value.length !== OBSERVATION_CAPTURE_CAPACITY)
      || value.length + dropped > record.observations) {
    throw new Error('invalid-profile-record');
  }
  let previous = 0;
  const records = value.map(item => {
    if (!integer(item?.observation) || item.observation === 0
        || item.observation > record.observations || item.observation <= previous
        || !REASONS.includes(item.reason) || !QUEUE_TRANSITIONS.includes(item.queueTransition)) {
      throw new Error('invalid-profile-record');
    }
    const captureStageMs = cleanCaptureStageMs(item.captureStageMs);
    if (!captureStageMs) throw new Error('invalid-profile-record');
    previous = item.observation;
    return {
      observation: item.observation,
      reason: item.reason,
      queueTransition: item.queueTransition,
      captureStageMs,
    };
  });
  return { records, droppedRecords: dropped };
}
function cleanRecord(record) {
  if (!record || !['sample', 'game', 'fromTurn', 'toTurn', 'observations', 'holds', 'errors'].every(k => integer(record[k]))
      || record.sample === 0 || !integer(record.endedAtMs) || !nonnegative(record.durationMs)
      || typeof record.accountingValid !== 'boolean'
      || !Number.isFinite(record.accountingErrorMs)) throw new Error('invalid-profile-record');
  const stageMs = numericMap(record.stageMs, DROP_PROFILE_STAGES, nonnegative);
  const phaseCalls = numericMap(record.phaseCalls, CALLS, integer);
  const reasonCounts = numericMap(record.reasonCounts, REASONS, integer);
  const dropAcceptance = cleanDropAcceptance(record.dropAcceptance, record.observations);
  const captureStageMs = cleanCaptureStageMs(record.captureStageMs);
  const observationCapture = cleanObservationCaptureEvidence(record);
  if (captureStageMs && sum(Object.values(captureStageMs)) - stageMs.capture > CAPTURE_ACCOUNTING_TOLERANCE_MS) {
    throw new Error('invalid-profile-capture-accounting');
  }
  if (observationCapture) {
    if (!captureStageMs) throw new Error('invalid-profile-record');
    for (const stage of CAPTURE_PROFILE_STAGES) {
      const evidenceTotal = sum(observationCapture.records.map(item => item.captureStageMs[stage]));
      if (evidenceTotal - captureStageMs[stage] > CAPTURE_ACCOUNTING_TOLERANCE_MS) throw new Error('invalid-profile-capture-accounting');
    }
  }
  const error = record.durationMs - sum(Object.values(stageMs));
  if (Math.abs(error - record.accountingErrorMs) > 0.11) throw new Error('invalid-profile-accounting');
  return { sample: record.sample, game: record.game, fromTurn: record.fromTurn, toTurn: record.toTurn,
    endedAtMs: record.endedAtMs, durationMs: record.durationMs, stageMs, phaseCalls, reasonCounts,
    observations: record.observations, holds: record.holds, errors: record.errors,
    ...(dropAcceptance ? { dropAcceptance } : {}),
    ...(captureStageMs ? { captureStageMs } : {}),
    ...(observationCapture ? {
      observationCaptureRecords: observationCapture.records,
      observationCaptureDropped: observationCapture.droppedRecords,
    } : {}),
    accountingValid: record.accountingValid && Math.abs(error) <= 1 };
}
function summarizeQueueAdvanceEvidence(records) {
  const measured = records.filter(r => r.dropAcceptance);
  const confirmed = measured.filter(r => r.dropAcceptance.confirmed);
  return {
    basis: 'post-send-queue-transition',
    authoritativeGameAcceptance: false,
    measuredIntervals: measured.length,
    unmeasuredIntervals: records.length - measured.length,
    advanceConfirmedIntervals: confirmed.length,
    advanceUnconfirmedIntervals: measured.length - confirmed.length,
    advanceConfirmedShare: measured.length ? round(confirmed.length / measured.length) : null,
    confirmLatencySeconds: stats(confirmed.map(r => r.dropAcceptance.confirmLatencyMs / 1000)),
    transitionCounts: Object.fromEntries(QUEUE_TRANSITIONS.map(transition => [transition,
      sum(measured.map(r => r.dropAcceptance.transitionCounts[transition]))])),
    confirmReasonCounts: Object.fromEntries(REASONS.map(reason => [reason,
      confirmed.filter(r => r.dropAcceptance.confirmReason === reason).length])),
  };
}
function summarizeCaptureProfile(records) {
  const measured = records.filter(r => r.captureStageMs);
  const durationTotal = sum(measured.map(r => r.durationMs));
  const captureTotal = sum(measured.map(r => r.stageMs.capture));
  const stageTotals = Object.fromEntries(CAPTURE_PROFILE_STAGES.map(stage => [stage,
    sum(measured.map(r => r.captureStageMs[stage]))]));
  const observationMeasured = records.filter(r => r.observationCaptureRecords);
  const observationRows = observationMeasured.flatMap(r => r.observationCaptureRecords);
  const totalObservations = sum(observationMeasured.map(r => r.observations));
  const screenshotTotal = sum(observationRows.map(r => r.captureStageMs.screenshot));
  const reasons = Object.fromEntries(REASONS.map(reason => {
    const rows = observationRows.filter(r => r.reason === reason);
    const reasonScreenshotTotal = sum(rows.map(r => r.captureStageMs.screenshot));
    return [reason, {
      observations: rows.length,
      captureSeconds: stats(rows.map(r => sum(Object.values(r.captureStageMs)) / 1000)),
      stageTotalsSeconds: Object.fromEntries(CAPTURE_PROFILE_STAGES.map(stage => [stage,
        round(sum(rows.map(r => r.captureStageMs[stage])) / 1000)])),
      stageMeanSeconds: Object.fromEntries(CAPTURE_PROFILE_STAGES.map(stage => [stage,
        rows.length ? round(sum(rows.map(r => r.captureStageMs[stage])) / rows.length / 1000) : null])),
      retainedScreenshotSharePercent: screenshotTotal > 0 ? round(reasonScreenshotTotal / screenshotTotal * 100) : null,
    }];
  }));
  return {
    measuredIntervals: measured.length,
    unmeasuredIntervals: records.length - measured.length,
    stages: Object.fromEntries(CAPTURE_PROFILE_STAGES.map(stage => [stage, {
      intervalSeconds: stats(measured.map(r => r.captureStageMs[stage] / 1000)),
      totalSeconds: measured.length ? round(stageTotals[stage] / 1000) : null,
      shareOfCapturePercent: captureTotal > 0 ? round(stageTotals[stage] / captureTotal * 100) : null,
      shareOfIntervalPercent: durationTotal > 0 ? round(stageTotals[stage] / durationTotal * 100) : null,
    }])),
    unaccountedCaptureSeconds: stats(measured.map(r =>
      (r.stageMs.capture - sum(Object.values(r.captureStageMs))) / 1000)),
    observationCapture: {
      measuredIntervals: observationMeasured.length,
      unmeasuredIntervals: records.length - observationMeasured.length,
      retainedRecords: observationRows.length,
      droppedRecords: sum(observationMeasured.map(r => r.observationCaptureDropped)),
      totalObservations,
      retainedShare: totalObservations > 0 ? round(observationRows.length / totalObservations) : null,
      queueTransitions: Object.fromEntries(QUEUE_TRANSITIONS.map(transition => [transition,
        observationRows.filter(r => r.queueTransition === transition).length])),
      reasonCounts: Object.fromEntries(REASONS.map(reason => [reason, reasons[reason].observations])),
      reasons,
    },
  };
}
function summarizeRows(records) {
  const durationTotal = sum(records.map(r => r.durationMs));
  return {
    samples: records.length,
    intervalSeconds: stats(records.map(r => r.durationMs / 1000)),
    phases: Object.fromEntries(DROP_PROFILE_STAGES.map(stage => [stage, {
      seconds: stats(records.map(r => r.stageMs[stage] / 1000)),
      sharePercent: durationTotal > 0 ? round(sum(records.map(r => r.stageMs[stage])) / durationTotal * 100) : null,
      callsPerInterval: CALLS.includes(stage) ? stats(records.map(r => r.phaseCalls[stage])) : null,
    }])),
    observationsPerInterval: stats(records.map(r => r.observations)),
    holdIntervals: records.filter(r => r.holds > 0).length,
    errorIntervals: records.filter(r => r.errors > 0).length,
    overlapIntervals: records.filter(r => r.stageMs.overlap > 0).length,
    reasonCounts: Object.fromEntries(REASONS.map(reason => [reason, sum(records.map(r => r.reasonCounts[reason]))])),
    queueAdvanceEvidence: summarizeQueueAdvanceEvidence(records),
    captureProfile: summarizeCaptureProfile(records),
  };
}
export function summarizeDropProfiles(snapshots) {
  const unique = new Map(), sessions = new Map();
  let duplicateSamples = 0;
  for (const snapshot of snapshots) {
    const p = snapshot?.dropProfile;
    if (snapshot?.schemaVersion !== 1 || p?.schemaVersion !== 1 || p.basis !== 'sent-to-sent'
        || p.acceptedDropsMeasured !== false || !/^[a-f0-9-]{36}$/.test(p.session || '')
        || p.capacity !== 128 || !integer(p.totalSamples) || !integer(p.evictedSamples)
        || !Array.isArray(p.records) || p.records.length > p.capacity
        || p.totalSamples !== p.evictedSamples + p.records.length) throw new Error('missing-or-invalid-drop-profile');
    sessions.set(p.session, Math.max(sessions.get(p.session) || 0, p.totalSamples));
    let previous = p.evictedSamples;
    for (const record of p.records) {
      const clean = cleanRecord(record);
      if (clean.sample !== previous + 1) throw new Error('invalid-profile-sequence');
      previous = clean.sample;
      const key = `${p.session}:${clean.sample}`;
      if (unique.has(key)) {
        if (JSON.stringify(unique.get(key)) !== JSON.stringify({ session: p.session, ...clean })) {
          throw new Error('conflicting-profile-sample');
        }
        duplicateSamples++;
      } else unique.set(key, { session: p.session, ...clean });
    }
  }
  const all = [...unique.values()];
  const usable = all.filter(r => r.accountingValid && r.durationMs > 0);
  const games = new Map();
  for (const r of usable) {
    const key = `${r.session}:${r.game}`;
    if (!games.has(key)) games.set(key, []);
    games.get(key).push(r);
  }
  return {
    basis: 'sent-to-sent', acceptedDropsMeasured: false,
    snapshotCount: snapshots.length, sessionCount: sessions.size,
    latestDropAtMs: all.length ? Math.max(...all.map(r => r.endedAtMs)) : null,
    duplicateSamples, missingSamples: sum([...sessions.values()]) - all.length,
    excludedSamples: all.length - usable.length,
    ...summarizeRows(usable),
    groups: {
      withoutHold: summarizeRows(usable.filter(r => r.holds === 0)),
      withHold: summarizeRows(usable.filter(r => r.holds > 0)),
      beforeTurn10: summarizeRows(usable.filter(r => r.fromTurn < 10)),
      fromTurn10: summarizeRows(usable.filter(r => r.fromTurn >= 10)),
    },
    games: [...games.values()].map(rows => ({ session: rows[0].session, game: rows[0].game,
      ...summarizeRows(rows) })),
    intervals: usable,
  };
}
export function formatDropProfileReport(report) {
  const f = n => n == null ? 'N/A' : n.toFixed(3);
  const lines = [
    'Soren91: complete sent-to-sent intervals (NOT game-accepted drops)',
    `samples=${report.samples} excluded=${report.excludedSamples} missing=${report.missingSamples} duplicates=${report.duplicateSamples}`,
    `latest_drop_unix_ms=${report.latestDropAtMs ?? 'N/A'}`,
  ];
  const queueEvidence = report.queueAdvanceEvidence;
  lines.push(`queue_advance_evidence(NOT authoritative game acceptance): measured=${queueEvidence.measuredIntervals} `
    + `unmeasured=${queueEvidence.unmeasuredIntervals} advance_confirmed=${queueEvidence.advanceConfirmedIntervals} `
    + `advance_unconfirmed=${queueEvidence.advanceUnconfirmedIntervals} confirmed_share=${f(queueEvidence.advanceConfirmedShare)}`);
  lines.push(`queue_advance_confirm_latency_s mean=${f(queueEvidence.confirmLatencySeconds.mean)} `
    + `p50=${f(queueEvidence.confirmLatencySeconds.p50)} p95=${f(queueEvidence.confirmLatencySeconds.p95)} `
    + `max=${f(queueEvidence.confirmLatencySeconds.max)}`);
  lines.push(`queue_transitions advanced=${queueEvidence.transitionCounts.advanced} `
    + `same=${queueEvidence.transitionCounts.same} unknown=${queueEvidence.transitionCounts.unknown}`);
  const capture = report.captureProfile;
  lines.push(`capture_stage_evidence measured=${capture.measuredIntervals} unmeasured=${capture.unmeasuredIntervals}`);
  lines.push('capture_stage\tmean_s\tp50_s\tp95_s\tmax_s\tshare_capture_%\tshare_total_%');
  for (const stage of CAPTURE_PROFILE_STAGES) {
    const row = capture.stages[stage];
    const s = row.intervalSeconds;
    lines.push(`${stage}\t${f(s.mean)}\t${f(s.p50)}\t${f(s.p95)}\t${f(s.max)}\t${f(row.shareOfCapturePercent)}\t${f(row.shareOfIntervalPercent)}`);
  }
  lines.push(`capture_unaccounted_s mean=${f(capture.unaccountedCaptureSeconds.mean)} `
    + `p50=${f(capture.unaccountedCaptureSeconds.p50)} p95=${f(capture.unaccountedCaptureSeconds.p95)} `
    + `max=${f(capture.unaccountedCaptureSeconds.max)}`);
  const observationCapture = capture.observationCapture;
  lines.push(`observation_capture_evidence measured=${observationCapture.measuredIntervals} `
    + `unmeasured=${observationCapture.unmeasuredIntervals} retained=${observationCapture.retainedRecords} `
    + `dropped=${observationCapture.droppedRecords} total_observations=${observationCapture.totalObservations} `
    + `retained_share=${f(observationCapture.retainedShare)}`);
  lines.push(`observation_capture_queue advanced=${observationCapture.queueTransitions.advanced} `
    + `same=${observationCapture.queueTransitions.same} unknown=${observationCapture.queueTransitions.unknown}`);
  lines.push('observation_capture_reason\tobs\tscreenshot_mean_s\tscreenshot_total_s\tgeometry_after_mean_s\tcapture_parts_mean_s\tretained_screenshot_share_%');
  for (const reason of REASONS) {
    const row = observationCapture.reasons[reason];
    if (!row.observations) continue;
    lines.push(`${reason}\t${row.observations}\t${f(row.stageMeanSeconds.screenshot)}\t${f(row.stageTotalsSeconds.screenshot)}`
      + `\t${f(row.stageMeanSeconds.geometryAfter)}\t${f(row.captureSeconds.mean)}\t${f(row.retainedScreenshotSharePercent)}`);
  }
  lines.push('phase\tmean_s\tp50_s\tp95_s\tmax_s\tshare_%\tmean_calls');
  const total = report.intervalSeconds;
  lines.push(`TOTAL\t${f(total.mean)}\t${f(total.p50)}\t${f(total.p95)}\t${f(total.max)}\t${report.samples ? '100.000' : 'N/A'}\tN/A`);
  for (const [phase, row] of Object.entries(report.phases)) {
    const s = row.seconds;
    lines.push(`${phase}\t${f(s.mean)}\t${f(s.p50)}\t${f(s.p95)}\t${f(s.max)}\t${f(row.sharePercent)}\t${f(row.callsPerInterval?.mean)}`);
  }
  return lines.join('\n') + '\n';
}
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    const args = process.argv.slice(2), json = args.includes('--json');
    const paths = args.filter(a => a !== '--json');
    if (!paths.length || paths.length > 64 || paths.some(p => p.startsWith('--'))) throw new Error('usage');
    const snapshots = paths.map(path => {
      const size = statSync(path);
      if (!size.isFile() || size.size > 2 * 1024 * 1024) throw new Error('invalid-input');
      return JSON.parse(readFileSync(path, 'utf8'));
    });
    const report = summarizeDropProfiles(snapshots);
    process.stdout.write(json ? JSON.stringify(report, null, 2) + '\n' : formatDropProfileReport(report));
    if (!report.samples) process.exitCode = 2;
  } catch {
    // No raw path, file content or exception text in a shared diagnostic log.
    process.stderr.write('drop-profile-unavailable: expected bounded v1 snapshots; usage: node soren91/summarize_drop_profile.mjs [--json] SNAPSHOT...\n');
    process.exitCode = 1;
  }
}
