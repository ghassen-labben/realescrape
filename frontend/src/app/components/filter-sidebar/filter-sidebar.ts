import { Component, DestroyRef, computed, effect, inject, input, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';

import {
  CONTACT_MODE_LABELS,
  EVENT_TYPE_LABELS,
  FEATURE_LABELS,
  FRESHNESS_OPTIONS,
  FreshnessOption,
  LeadFilterState,
  LeadsFacets,
  PROPERTY_TYPE_LABELS,
  ROOMS_OPTIONS,
  SOURCE_LABELS,
  TRANSACTION_LABELS,
  TUNISIAN_GOVERNORATES,
} from '../../models/lead.model';

const TX_KEYS = ['SALE', 'RENT', 'SHORT_RENT'] as const;
const PROP_TYPE_KEYS = [
  'APARTMENT',
  'VILLA_HOUSE',
  'LAND_FARM',
  'OFFICE',
  'COMMERCIAL',
  'OTHER',
] as const;
const SOURCE_KEYS = [
  'tayara',
  'mubawab',
  'menzili',
  'tunisie_annonce',
  'afariat',
  'fb_marketplace',
  'fb_group',
  'fb_lead_webhook',
] as const;
const CONTACT_KEYS = ['PHONE', 'INBOX_ONLY', 'SOURCE_URL_FALLBACK'] as const;
const EVENT_KEYS = ['NEW_OWNER_LEAD', 'PRICE_DROP', 'RELISTED', 'STALE_UNSOLD'] as const;
const FEATURE_KEYS = [
  'titre_bleu',
  'elevator',
  'central_heating',
  'air_conditioning',
  'pool',
] as const;

@Component({
  selector: 'app-filter-sidebar',
  imports: [FormsModule],
  templateUrl: './filter-sidebar.html',
  styleUrl: './filter-sidebar.css',
})
export class FilterSidebar {
  private readonly destroyRef = inject(DestroyRef);
  private debounceTimer: ReturnType<typeof setTimeout> | null = null;

  readonly filters = input.required<LeadFilterState>();
  readonly facets = input<LeadsFacets | null>(null);
  readonly activeFilterCount = input<number>(0);

  readonly filtersChange = output<Partial<LeadFilterState>>();
  readonly resetFilters = output<void>();

  protected readonly txKeys = TX_KEYS;
  protected readonly propTypeKeys = PROP_TYPE_KEYS;
  protected readonly roomsOptions = ROOMS_OPTIONS;
  protected readonly sourceKeys = SOURCE_KEYS;
  protected readonly contactKeys = CONTACT_KEYS;
  protected readonly eventKeys = EVENT_KEYS;
  protected readonly featureKeys = FEATURE_KEYS;
  protected readonly freshnessOptions = FRESHNESS_OPTIONS;

  protected readonly txLabels = TRANSACTION_LABELS;
  protected readonly propTypeLabels = PROPERTY_TYPE_LABELS;
  protected readonly sourceLabels = SOURCE_LABELS;
  protected readonly contactLabels = CONTACT_MODE_LABELS;
  protected readonly eventLabels = EVENT_TYPE_LABELS;
  protected readonly featureLabels = FEATURE_LABELS;

  // Draft values for debounced numeric inputs
  protected readonly minPriceDraft = signal<string>('');
  protected readonly maxPriceDraft = signal<string>('');
  protected readonly minSurfaceDraft = signal<string>('');
  protected readonly maxSurfaceDraft = signal<string>('');
  protected readonly trustMinPercent = signal<number>(40);

  // Sync draft values whenever external filter state changes (URL / reset / chip removal)
  constructor() {
    effect(() => {
      const f = this.filters();
      this.minPriceDraft.set(f.min_price !== null ? String(f.min_price) : '');
      this.maxPriceDraft.set(f.max_price !== null ? String(f.max_price) : '');
      this.minSurfaceDraft.set(f.min_surface !== null ? String(f.min_surface) : '');
      this.maxSurfaceDraft.set(f.max_surface !== null ? String(f.max_surface) : '');
      const score = f.max_samsar_score ?? 0.6;
      this.trustMinPercent.set(Math.round((1 - score) * 100));
    });

    this.destroyRef.onDestroy(() => {
      if (this.debounceTimer !== null) {
        clearTimeout(this.debounceTimer);
      }
    });
  }

  protected readonly governorateOptions = computed(() => {
    const f = this.facets();
    const counts = new Map<string, number>();
    for (const g of f?.governorates ?? []) {
      counts.set(g.value, g.count);
    }
    const merged = new Set<string>([...counts.keys(), ...TUNISIAN_GOVERNORATES]);
    return [...merged]
      .sort((a, b) => {
        const ca = counts.get(a) ?? 0;
        const cb = counts.get(b) ?? 0;
        if (ca !== cb) return cb - ca;
        return a.localeCompare(b, 'fr');
      })
      .map((value) => ({ value, count: counts.get(value) ?? 0 }));
  });

  protected readonly delegationOptions = computed(() => {
    const gov = this.filters().governorate;
    if (!gov) return [];
    const match = (this.facets()?.governorates ?? []).find(
      (g) => g.value.toLowerCase() === gov.toLowerCase(),
    );
    return match?.delegations ?? [];
  });

  protected readonly txCountMap = computed(() => this.toMap(this.facets()?.transaction_types));
  protected readonly propTypeCountMap = computed(() => this.toMap(this.facets()?.property_types));
  protected readonly roomCountMap = computed(() => this.toMap(this.facets()?.rooms_codes));
  protected readonly sourceCountMap = computed(() => this.toMap(this.facets()?.sources));
  protected readonly contactCountMap = computed(() => this.toMap(this.facets()?.contact_modes));
  protected readonly eventCountMap = computed(() => this.toMap(this.facets()?.event_types));
  protected readonly featureCountMap = computed(() => this.toMap(this.facets()?.features));

  protected readonly budgetPresets = computed(() => {
    const txs = this.filters().transaction_types;
    if (txs.length === 1 && txs[0] === 'RENT') {
      return [
        { label: '≤ 1 000', min: null, max: 1000 },
        { label: '1k – 2k', min: 1000, max: 2000 },
        { label: '2k – 4k', min: 2000, max: 4000 },
      ];
    }
    return [
      { label: '≤ 200k', min: null, max: 200000 },
      { label: '200k – 400k', min: 200000, max: 400000 },
      { label: '400k – 800k', min: 400000, max: 800000 },
    ];
  });

  private toMap(items: { value: string; count: number }[] | undefined): Map<string, number> {
    const map = new Map<string, number>();
    for (const item of items ?? []) {
      map.set(item.value, item.count);
    }
    return map;
  }

  protected toggleMulti(
    field:
      | 'transaction_types'
      | 'property_types'
      | 'rooms_codes'
      | 'sources'
      | 'contact_modes'
      | 'event_types'
      | 'features',
    value: string,
  ): void {
    const current = this.filters()[field];
    const next = current.includes(value)
      ? current.filter((v) => v !== value)
      : [...current, value];
    this.filtersChange.emit({ [field]: next, offset: 0 });
  }

  protected onGovernorateChange(gov: string): void {
    this.filtersChange.emit({ governorate: gov, delegation: '', offset: 0 });
  }

  protected onDelegationChange(delegation: string): void {
    this.filtersChange.emit({ delegation, offset: 0 });
  }

  protected onFreshnessChange(freshness: FreshnessOption): void {
    this.filtersChange.emit({ freshness, offset: 0 });
  }

  protected onCheckboxChange(
    field: 'has_price_drop' | 'multi_portal_only' | 'exclude_no_agencies_declared',
    checked: boolean,
  ): void {
    this.filtersChange.emit({ [field]: checked, offset: 0 });
  }

  protected applyBudgetPreset(min: number | null, max: number | null): void {
    this.minPriceDraft.set(min !== null ? String(min) : '');
    this.maxPriceDraft.set(max !== null ? String(max) : '');
    this.filtersChange.emit({ min_price: min, max_price: max, offset: 0 });
  }

  protected onNumericDraftChange(
    field: 'min_price' | 'max_price' | 'min_surface' | 'max_surface',
    rawValue: string,
  ): void {
    if (field === 'min_price') this.minPriceDraft.set(rawValue);
    if (field === 'max_price') this.maxPriceDraft.set(rawValue);
    if (field === 'min_surface') this.minSurfaceDraft.set(rawValue);
    if (field === 'max_surface') this.maxSurfaceDraft.set(rawValue);
    this.scheduleNumericEmit();
  }

  protected onTrustSliderChange(percentRaw: string): void {
    const pct = Math.max(40, Math.min(100, Number(percentRaw) || 40));
    this.trustMinPercent.set(pct);
    const maxSamsar = pct <= 40 ? null : Number(((100 - pct) / 100).toFixed(2));
    this.scheduleEmit({ max_samsar_score: maxSamsar, offset: 0 });
  }

  private scheduleNumericEmit(): void {
    const parse = (raw: string): number | null => {
      const cleaned = raw.trim();
      if (!cleaned) return null;
      const num = Number(cleaned);
      return Number.isFinite(num) && num >= 0 ? num : null;
    };
    this.scheduleEmit({
      min_price: parse(this.minPriceDraft()),
      max_price: parse(this.maxPriceDraft()),
      min_surface: parse(this.minSurfaceDraft()),
      max_surface: parse(this.maxSurfaceDraft()),
      offset: 0,
    });
  }

  private scheduleEmit(patch: Partial<LeadFilterState>): void {
    if (this.debounceTimer !== null) {
      clearTimeout(this.debounceTimer);
    }
    this.debounceTimer = setTimeout(() => {
      this.filtersChange.emit(patch);
      this.debounceTimer = null;
    }, 300);
  }
}
