import { Component, computed, input, output, signal } from '@angular/core';

import {
  EVENT_TYPE_LABELS,
  FEATURE_LABELS,
  LeadItem,
  PROPERTY_TYPE_LABELS,
  SOURCE_LABELS,
  TRANSACTION_LABELS,
} from '../../models/lead.model';
import {
  buildWhatsAppUrl,
  formatPhoneDisplay,
  formatPriceDelta,
  formatPricePerM2,
  formatPriceTnd,
  formatRelativeDate,
  formatSurface,
  maskPhone,
  trustPercentFromSamsarScore,
} from '../../utils/formatters';

const FEATURE_KEYS = ['titre_bleu', 'elevator', 'central_heating', 'air_conditioning', 'pool'];

@Component({
  selector: 'app-lead-card',
  templateUrl: './lead-card.html',
  styleUrl: './lead-card.css',
})
export class LeadCard {
  readonly lead = input.required<LeadItem>();
  readonly openDetail = output<string>();

  protected readonly phoneRevealed = signal(false);
  protected readonly copied = signal(false);
  protected readonly imageFailed = signal(false);

  protected readonly txLabel = computed(
    () => TRANSACTION_LABELS[this.lead().transaction_type] ?? this.lead().transaction_type,
  );
  protected readonly propTypeLabel = computed(
    () => PROPERTY_TYPE_LABELS[this.lead().property_type] ?? this.lead().property_type,
  );
  protected readonly priceText = computed(() =>
    formatPriceTnd(this.lead().price_tnd, this.lead().transaction_type),
  );
  protected readonly priceDelta = computed(() => formatPriceDelta(this.lead().last_price_drop_tnd));
  protected readonly pricePerM2 = computed(() => {
    const l = this.lead();
    if (l.transaction_type !== 'SALE' || !l.price_tnd || Number(l.price_tnd) < 1000) {
      return null;
    }
    return formatPricePerM2(l.price_per_m2);
  });
  protected readonly surfaceText = computed(() => formatSurface(this.lead().surface_m2));
  protected readonly relativeSeen = computed(() => formatRelativeDate(this.lead().first_seen_at));
  protected readonly trustPct = computed(() =>
    trustPercentFromSamsarScore(this.lead().samsar_score),
  );
  protected readonly maskedPhone = computed(() => maskPhone(this.lead().contact_phone_e164));
  protected readonly displayPhone = computed(() =>
    formatPhoneDisplay(this.lead().contact_phone_e164),
  );
  protected readonly whatsAppUrl = computed(() =>
    buildWhatsAppUrl(this.lead().contact_phone_e164, this.lead().title),
  );
  protected readonly locationText = computed(() => {
    const l = this.lead();
    const parts = [l.delegation, l.governorate].filter((p): p is string => Boolean(p));
    return parts.length > 0 ? parts.join(', ') : 'Localisation non précisée';
  });
  protected readonly sourceBadges = computed(() =>
    (this.lead().sources_seen ?? []).map((src) => ({
      code: src,
      label: SOURCE_LABELS[src] ?? src,
    })),
  );
  protected readonly signalEvents = computed(() =>
    (this.lead().lifecycle_events ?? [])
      .filter((ev) => ev !== 'NEW_OWNER_LEAD')
      .map((ev) => ({ code: ev, label: EVENT_TYPE_LABELS[ev] ?? ev })),
  );
  protected readonly featureTags = computed(() => {
    const attrs = this.lead().attributes ?? {};
    return FEATURE_KEYS.filter((k) => attrs[k] === true).map((k) => FEATURE_LABELS[k] ?? k);
  });

  protected revealPhone(event: Event): void {
    event.stopPropagation();
    this.phoneRevealed.set(true);
  }

  protected copyPhone(event: Event): void {
    event.stopPropagation();
    const phone = this.lead().contact_phone_e164;
    if (!phone || !navigator.clipboard) return;
    navigator.clipboard.writeText(phone).then(() => {
      this.copied.set(true);
      setTimeout(() => this.copied.set(false), 1800);
    });
  }

  protected onImageError(): void {
    this.imageFailed.set(true);
  }

  protected onOpen(): void {
    this.openDetail.emit(this.lead().id);
  }
}
