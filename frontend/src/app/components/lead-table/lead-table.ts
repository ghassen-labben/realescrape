import { Component, input, output, signal } from '@angular/core';

import {
  EVENT_TYPE_LABELS,
  LeadItem,
  PROPERTY_TYPE_LABELS,
  SOURCE_LABELS,
  TRANSACTION_LABELS,
} from '../../models/lead.model';
import {
  buildWhatsAppUrl,
  formatPhoneDisplay,
  formatPriceDelta,
  formatPriceTnd,
  formatRelativeDate,
  formatSurface,
  maskPhone,
  trustPercentFromSamsarScore,
} from '../../utils/formatters';

@Component({
  selector: 'app-lead-table',
  templateUrl: './lead-table.html',
  styleUrl: './lead-table.css',
})
export class LeadTable {
  readonly leads = input.required<LeadItem[]>();
  readonly openDetail = output<string>();

  protected readonly revealedIds = signal<ReadonlySet<string>>(new Set());

  protected readonly txLabels = TRANSACTION_LABELS;
  protected readonly propTypeLabels = PROPERTY_TYPE_LABELS;
  protected readonly sourceLabels = SOURCE_LABELS;
  protected readonly eventLabels = EVENT_TYPE_LABELS;

  protected readonly formatPrice = formatPriceTnd;
  protected readonly formatDelta = formatPriceDelta;
  protected readonly formatSurface = formatSurface;
  protected readonly formatRelDate = formatRelativeDate;
  protected readonly maskPhone = maskPhone;
  protected readonly formatPhone = formatPhoneDisplay;
  protected readonly trustPct = trustPercentFromSamsarScore;
  protected readonly buildWa = buildWhatsAppUrl;

  protected locationOf(lead: LeadItem): string {
    return [lead.delegation, lead.governorate].filter(Boolean).join(', ') || '—';
  }

  protected isRevealed(id: string): boolean {
    return this.revealedIds().has(id);
  }

  protected revealPhone(event: Event, id: string): void {
    event.stopPropagation();
    const next = new Set(this.revealedIds());
    next.add(id);
    this.revealedIds.set(next);
  }
}
