import { Component, HostListener, computed, effect, inject, input, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';

import {
  EVENT_TYPE_LABELS,
  FEATURE_LABELS,
  LeadDetail,
  PROPERTY_TYPE_LABELS,
  SOURCE_LABELS,
  SamsarFlagResponse,
  TRANSACTION_LABELS,
} from '../../models/lead.model';
import { LeadsService } from '../../services/leads.service';
import {
  buildWhatsAppUrl,
  formatExactDate,
  formatPhoneDisplay,
  formatPriceDelta,
  formatPricePerM2,
  formatPriceTnd,
  formatSurface,
  maskPhone,
  trustPercentFromSamsarScore,
} from '../../utils/formatters';

const AGENCY_STORAGE_KEY = 'realescrape_agency_id';

@Component({
  selector: 'app-lead-detail-drawer',
  imports: [FormsModule],
  templateUrl: './lead-detail-drawer.html',
  styleUrl: './lead-detail-drawer.css',
})
export class LeadDetailDrawer {
  private readonly leadsService = inject(LeadsService);

  readonly leadId = input.required<string>();
  readonly closed = output<void>();
  readonly leadMutated = output<{ action: 'flagged' | 'dnc' | 'suppressed'; message: string }>();

  protected readonly detail = signal<LeadDetail | null>(null);
  protected readonly loading = signal(true);
  protected readonly errorMsg = signal('');
  protected readonly phoneRevealed = signal(false);
  protected readonly copied = signal(false);

  // Samsar flag form
  protected readonly showFlagForm = signal(false);
  protected readonly agencyId = signal(this.readSavedAgencyId());
  protected readonly flagNotes = signal('');
  protected readonly flagBusy = signal(false);
  protected readonly flagFeedback = signal<SamsarFlagResponse | null>(null);
  protected readonly flagError = signal('');

  // DNC two-step confirmation
  protected readonly showDncConfirm = signal(false);
  protected readonly dncReason = signal('Demande de retrait INPDP (Loi 2004-63)');
  protected readonly dncBusy = signal(false);
  protected readonly dncError = signal('');

  protected readonly txLabels = TRANSACTION_LABELS;
  protected readonly propTypeLabels = PROPERTY_TYPE_LABELS;
  protected readonly sourceLabels = SOURCE_LABELS;
  protected readonly eventLabels = EVENT_TYPE_LABELS;
  protected readonly featureLabels = FEATURE_LABELS;

  protected readonly formatPrice = formatPriceTnd;
  protected readonly formatDelta = formatPriceDelta;
  protected readonly formatPpm = formatPricePerM2;
  protected readonly formatSurface = formatSurface;
  protected readonly formatDate = formatExactDate;
  protected readonly maskPhone = maskPhone;
  protected readonly formatPhone = formatPhoneDisplay;
  protected readonly trustPct = trustPercentFromSamsarScore;

  protected readonly whatsAppUrl = computed(() => {
    const d = this.detail();
    return d ? buildWhatsAppUrl(d.contact_phone_e164, d.title) : null;
  });

  protected readonly featureList = computed(() => {
    const attrs = this.detail()?.attributes ?? {};
    return Object.entries(attrs)
      .filter(([, v]) => v === true)
      .map(([k]) => FEATURE_LABELS[k] ?? k);
  });

  protected readonly pricePerM2Text = computed(() => {
    const d = this.detail();
    if (!d || d.transaction_type !== 'SALE' || !d.price_tnd || Number(d.price_tnd) < 1000) {
      return null;
    }
    return formatPricePerM2(d.price_per_m2);
  });

  protected readonly locationText = computed(() => {
    const d = this.detail();
    if (!d) return 'Non précisée';
    const parts = [d.delegation, d.governorate].filter((v): v is string => Boolean(v));
    return parts.length > 0 ? parts.join(', ') : 'Non précisée';
  });

  protected readonly dncTarget = computed(() => {
    const d = this.detail();
    if (!d) return null;
    if (d.contact_phone_e164) {
      return { type: 'PHONE_E164' as const, value: d.contact_phone_e164, label: formatPhoneDisplay(d.contact_phone_e164) };
    }
    if (d.contact_handle) {
      return { type: 'PLATFORM_HANDLE' as const, value: d.contact_handle, label: d.contact_handle };
    }
    return null;
  });

  constructor() {
    effect(() => {
      const id = this.leadId();
      this.fetchDetail(id);
    });
  }

  @HostListener('document:keydown.escape')
  onEscape(): void {
    this.closed.emit();
  }

  private readSavedAgencyId(): string {
    try {
      return localStorage.getItem(AGENCY_STORAGE_KEY) || '';
    } catch {
      return '';
    }
  }

  private saveAgencyId(value: string): void {
    try {
      localStorage.setItem(AGENCY_STORAGE_KEY, value);
    } catch {
      // Ignore storage errors
    }
  }

  protected fetchDetail(id: string): void {
    this.loading.set(true);
    this.errorMsg.set('');
    this.detail.set(null);
    this.phoneRevealed.set(false);
    this.showFlagForm.set(false);
    this.showDncConfirm.set(false);
    this.flagFeedback.set(null);
    this.flagError.set('');
    this.dncError.set('');

    this.leadsService.getLeadDetail(id).subscribe({
      next: (data) => {
        this.detail.set(data);
        this.loading.set(false);
      },
      error: (err) => {
        this.errorMsg.set(
          err?.status === 404
            ? 'Cette annonce n’est plus disponible (retirée, masquée INPDP ou classée agence).'
            : 'Impossible de charger le détail de l’annonce.',
        );
        this.loading.set(false);
      },
    });
  }

  protected copyPhone(): void {
    const phone = this.detail()?.contact_phone_e164;
    if (!phone || !navigator.clipboard) return;
    navigator.clipboard.writeText(phone).then(() => {
      this.copied.set(true);
      setTimeout(() => this.copied.set(false), 1800);
    });
  }

  protected submitSamsarFlag(): void {
    const d = this.detail();
    const agency = this.agencyId().trim();
    if (!d || !agency) {
      this.flagError.set('Indiquez l’identifiant de votre agence.');
      return;
    }
    this.flagBusy.set(true);
    this.flagError.set('');
    this.saveAgencyId(agency);

    this.leadsService.flagSamsar(d.advertiser_id, agency, this.flagNotes()).subscribe({
      next: (res) => {
        this.flagBusy.set(false);
        this.flagFeedback.set(res);
        if (res.classification === 'PRO_OR_SAMSAR') {
          this.leadMutated.emit({
            action: 'suppressed',
            message: 'Annonceur classé agence/samsar et retiré des résultats.',
          });
          this.closed.emit();
        } else {
          this.fetchDetail(d.id);
          this.leadMutated.emit({
            action: 'flagged',
            message: `Signalement enregistré (score : ${Math.round(res.samsar_score * 100)} %).`,
          });
        }
      },
      error: (err) => {
        this.flagBusy.set(false);
        this.flagError.set(err?.error?.detail || 'Erreur lors du signalement.');
      },
    });
  }

  protected confirmDnc(): void {
    const target = this.dncTarget();
    if (!target) return;
    this.dncBusy.set(true);
    this.dncError.set('');

    this.leadsService.registerDnc(target.type, target.value, this.dncReason()).subscribe({
      next: (res) => {
        this.dncBusy.set(false);
        this.leadMutated.emit({
          action: 'dnc',
          message: `Contact ajouté à la liste rouge INPDP (${res.suppressed_properties} annonce(s) masquée(s)).`,
        });
        this.closed.emit();
      },
      error: (err) => {
        this.dncBusy.set(false);
        this.dncError.set(err?.error?.detail || 'Échec de l’ajout à la liste rouge.');
      },
    });
  }

  protected onBackdropClick(event: MouseEvent): void {
    if (event.target === event.currentTarget) {
      this.closed.emit();
    }
  }
}
