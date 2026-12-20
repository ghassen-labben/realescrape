import { FreshnessOption } from '../models/lead.model';

const numberFormatter = new Intl.NumberFormat('fr-TN', {
  maximumFractionDigits: 0,
});

const dateFormatter = new Intl.DateTimeFormat('fr-TN', {
  day: '2-digit',
  month: 'short',
  year: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
});

export function formatPriceTnd(value: string | number | null | undefined, txType?: string): string {
  if (value === null || value === undefined || value === '') {
    return 'Prix non précisé';
  }
  const num = Number(value);
  if (!Number.isFinite(num)) {
    return 'Prix non précisé';
  }
  const formatted = `${numberFormatter.format(num)} TND`;
  if (txType === 'RENT') {
    return `${formatted} / mois`;
  }
  if (txType === 'SHORT_RENT') {
    return `${formatted} / nuit`;
  }
  return formatted;
}

export function formatPriceDelta(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === '') {
    return '';
  }
  const num = Number(value);
  if (!Number.isFinite(num) || num <= 0) {
    return '';
  }
  return `-${numberFormatter.format(num)} TND`;
}

export function formatSurface(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === '') {
    return '—';
  }
  const num = Number(value);
  if (!Number.isFinite(num)) {
    return '—';
  }
  return `${numberFormatter.format(num)} m²`;
}

export function formatPricePerM2(value: string | number | null | undefined): string | null {
  if (value === null || value === undefined || value === '') {
    return null;
  }
  const num = Number(value);
  if (!Number.isFinite(num) || num <= 0) {
    return null;
  }
  return `${numberFormatter.format(num)} TND/m²`;
}

export function maskPhone(e164: string | null | undefined): string {
  if (!e164) {
    return '';
  }
  const digits = e164.replace(/\D/g, '');
  if (digits.length >= 11 && digits.startsWith('216')) {
    const local = digits.slice(3);
    return `+216 ${local.slice(0, 2)} ••• •${local.slice(-2)}`;
  }
  if (digits.length >= 4) {
    return `•••• ${digits.slice(-2)}`;
  }
  return '••••••';
}

export function formatPhoneDisplay(e164: string | null | undefined): string {
  if (!e164) {
    return '';
  }
  const digits = e164.replace(/\D/g, '');
  if (digits.length === 11 && digits.startsWith('216')) {
    const local = digits.slice(3);
    return `+216 ${local.slice(0, 2)} ${local.slice(2, 5)} ${local.slice(5)}`;
  }
  return e164;
}

export function buildWhatsAppUrl(e164: string | null | undefined, title?: string): string | null {
  if (!e164) {
    return null;
  }
  const digits = e164.replace(/\D/g, '');
  if (!digits) {
    return null;
  }
  const msg = title
    ? `Bonjour, je vous contacte au sujet de votre annonce : ${title}`
    : 'Bonjour, je vous contacte au sujet de votre annonce immobilière.';
  return `https://wa.me/${digits}?text=${encodeURIComponent(msg)}`;
}

export function formatRelativeDate(iso: string | null | undefined): string {
  if (!iso) {
    return '—';
  }
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return '—';
  }
  const diffSec = Math.floor((Date.now() - date.getTime()) / 1000);
  if (diffSec < 60) {
    return 'À l’instant';
  }
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) {
    return `Il y a ${diffMin} min`;
  }
  const diffHours = Math.floor(diffMin / 60);
  if (diffHours < 24) {
    return `Il y a ${diffHours} h`;
  }
  const diffDays = Math.floor(diffHours / 24);
  if (diffDays === 1) {
    return 'Hier';
  }
  if (diffDays < 30) {
    return `Il y a ${diffDays} j`;
  }
  return dateFormatter.format(date);
}

export function formatExactDate(iso: string | null | undefined): string {
  if (!iso) {
    return '—';
  }
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return '—';
  }
  return dateFormatter.format(date);
}

export function trustPercentFromSamsarScore(score: number): number {
  const clamped = Math.max(0, Math.min(1, score));
  return Math.round((1 - clamped) * 100);
}

export function computeFirstSeenAfterIso(freshness: FreshnessOption): string | null {
  if (freshness === 'all') {
    return null;
  }
  const now = Date.now();
  const hours = freshness === '24h' ? 24 : freshness === '7d' ? 24 * 7 : 24 * 30;
  return new Date(now - hours * 3600 * 1000).toISOString();
}
