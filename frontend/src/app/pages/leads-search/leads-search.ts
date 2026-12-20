import { Component, DestroyRef, OnInit, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, ParamMap, Params, Router } from '@angular/router';

import { FilterSidebar } from '../../components/filter-sidebar/filter-sidebar';
import { LeadCard } from '../../components/lead-card/lead-card';
import { LeadDetailDrawer } from '../../components/lead-detail-drawer/lead-detail-drawer';
import { LeadTable } from '../../components/lead-table/lead-table';
import { SocialClipDrawer } from '../../components/social-clip-drawer/social-clip-drawer';
import {
  BulkSocialClipResponse,
  CONTACT_MODE_LABELS,
  DEFAULT_FILTER_STATE,
  EVENT_TYPE_LABELS,
  FEATURE_LABELS,
  FRESHNESS_OPTIONS,
  FreshnessOption,
  LeadFilterState,
  LeadItem,
  LeadSortOption,
  LeadsFacets,
  PROPERTY_TYPE_LABELS,
  SORT_OPTIONS,
  SOURCE_LABELS,
  SocialClipResponse,
  TRANSACTION_LABELS,
} from '../../models/lead.model';
import { LeadsService } from '../../services/leads.service';

interface ActiveChip {
  id: string;
  label: string;
  remove: () => void;
}

const VALID_SORTS = new Set<LeadSortOption>(SORT_OPTIONS.map((s) => s.value));
const VALID_FRESHNESS = new Set<FreshnessOption>(FRESHNESS_OPTIONS.map((f) => f.value));
const VALID_PAGE_SIZES = new Set([12, 24, 48]);

@Component({
  selector: 'app-leads-search',
  imports: [FormsModule, FilterSidebar, LeadCard, LeadTable, LeadDetailDrawer, SocialClipDrawer],
  templateUrl: './leads-search.html',
  styleUrl: './leads-search.css',
})
export class LeadsSearchPage implements OnInit {
  private readonly leadsService = inject(LeadsService);
  private readonly route = inject(ActivatedRoute);
  private readonly router = inject(Router);
  private readonly destroyRef = inject(DestroyRef);

  private searchTimer: ReturnType<typeof setTimeout> | null = null;
  private toastTimer: ReturnType<typeof setTimeout> | null = null;

  protected readonly filters = signal<LeadFilterState>({ ...DEFAULT_FILTER_STATE });
  protected readonly searchDraft = signal('');
  protected readonly leads = signal<LeadItem[]>([]);
  protected readonly total = signal(0);
  protected readonly facets = signal<LeadsFacets | null>(null);
  protected readonly loading = signal(true);
  protected readonly errorMsg = signal('');

  protected readonly viewMode = signal<'grid' | 'table'>('grid');
  protected readonly mobileFiltersOpen = signal(false);
  protected readonly selectedLeadId = signal<string | null>(null);
  protected readonly socialClipOpen = signal(false);
  protected readonly toast = signal<string>('');

  protected readonly sortOptions = SORT_OPTIONS;
  protected readonly skeletonItems = [1, 2, 3, 4, 5, 6];

  protected readonly currentPage = computed(
    () => Math.floor(this.filters().offset / this.filters().limit) + 1,
  );
  protected readonly totalPages = computed(() =>
    Math.max(1, Math.ceil(this.total() / this.filters().limit)),
  );
  protected readonly pageRangeStart = computed(() =>
    this.total() === 0 ? 0 : this.filters().offset + 1,
  );
  protected readonly pageRangeEnd = computed(() =>
    Math.min(this.total(), this.filters().offset + this.leads().length),
  );
  protected readonly visiblePages = computed(() => {
    const total = this.totalPages();
    const cur = this.currentPage();
    const start = Math.max(1, cur - 2);
    const end = Math.min(total, start + 4);
    const adjustedStart = Math.max(1, end - 4);
    const pages: number[] = [];
    for (let i = adjustedStart; i <= end; i++) {
      pages.push(i);
    }
    return pages;
  });

  protected readonly activeChips = computed<ActiveChip[]>(() => {
    const f = this.filters();
    const chips: ActiveChip[] = [];

    if (f.q.trim()) {
      chips.push({
        id: 'chip-q',
        label: `« ${f.q.trim()} »`,
        remove: () => {
          this.searchDraft.set('');
          this.patchFilters({ q: '', offset: 0 });
        },
      });
    }
    if (f.governorate) {
      chips.push({
        id: 'chip-gov',
        label: `Gouvernorat : ${f.governorate}`,
        remove: () => this.patchFilters({ governorate: '', delegation: '', offset: 0 }),
      });
    }
    if (f.delegation) {
      chips.push({
        id: 'chip-deleg',
        label: `Délégation : ${f.delegation}`,
        remove: () => this.patchFilters({ delegation: '', offset: 0 }),
      });
    }
    for (const tx of f.transaction_types) {
      chips.push({
        id: `chip-tx-${tx}`,
        label: TRANSACTION_LABELS[tx] ?? tx,
        remove: () =>
          this.patchFilters({
            transaction_types: f.transaction_types.filter((v) => v !== tx),
            offset: 0,
          }),
      });
    }
    for (const pt of f.property_types) {
      chips.push({
        id: `chip-type-${pt}`,
        label: PROPERTY_TYPE_LABELS[pt] ?? pt,
        remove: () =>
          this.patchFilters({
            property_types: f.property_types.filter((v) => v !== pt),
            offset: 0,
          }),
      });
    }
    for (const room of f.rooms_codes) {
      chips.push({
        id: `chip-room-${room.replace('+', '')}`,
        label: room,
        remove: () =>
          this.patchFilters({
            rooms_codes: f.rooms_codes.filter((v) => v !== room),
            offset: 0,
          }),
      });
    }
    if (f.min_price !== null) {
      chips.push({
        id: 'chip-min-price',
        label: `Prix ≥ ${f.min_price.toLocaleString('fr-TN')} TND`,
        remove: () => this.patchFilters({ min_price: null, offset: 0 }),
      });
    }
    if (f.max_price !== null) {
      chips.push({
        id: 'chip-max-price',
        label: `Prix ≤ ${f.max_price.toLocaleString('fr-TN')} TND`,
        remove: () => this.patchFilters({ max_price: null, offset: 0 }),
      });
    }
    if (f.min_surface !== null) {
      chips.push({
        id: 'chip-min-surface',
        label: `Surface ≥ ${f.min_surface} m²`,
        remove: () => this.patchFilters({ min_surface: null, offset: 0 }),
      });
    }
    if (f.max_surface !== null) {
      chips.push({
        id: 'chip-max-surface',
        label: `Surface ≤ ${f.max_surface} m²`,
        remove: () => this.patchFilters({ max_surface: null, offset: 0 }),
      });
    }
    for (const src of f.sources) {
      chips.push({
        id: `chip-src-${src}`,
        label: SOURCE_LABELS[src] ?? src,
        remove: () =>
          this.patchFilters({ sources: f.sources.filter((v) => v !== src), offset: 0 }),
      });
    }
    for (const cm of f.contact_modes) {
      chips.push({
        id: `chip-cm-${cm}`,
        label: CONTACT_MODE_LABELS[cm] ?? cm,
        remove: () =>
          this.patchFilters({
            contact_modes: f.contact_modes.filter((v) => v !== cm),
            offset: 0,
          }),
      });
    }
    for (const ev of f.event_types) {
      chips.push({
        id: `chip-ev-${ev}`,
        label: EVENT_TYPE_LABELS[ev] ?? ev,
        remove: () =>
          this.patchFilters({ event_types: f.event_types.filter((v) => v !== ev), offset: 0 }),
      });
    }
    for (const feat of f.features) {
      chips.push({
        id: `chip-feat-${feat}`,
        label: FEATURE_LABELS[feat] ?? feat,
        remove: () =>
          this.patchFilters({ features: f.features.filter((v) => v !== feat), offset: 0 }),
      });
    }
    if (f.has_price_drop) {
      chips.push({
        id: 'chip-price-drop',
        label: 'Baisse de prix uniquement',
        remove: () => this.patchFilters({ has_price_drop: false, offset: 0 }),
      });
    }
    if (f.multi_portal_only) {
      chips.push({
        id: 'chip-multi-portal',
        label: 'Multi-portails',
        remove: () => this.patchFilters({ multi_portal_only: false, offset: 0 }),
      });
    }
    if (f.exclude_no_agencies_declared) {
      chips.push({
        id: 'chip-excl-no-agencies',
        label: 'Sans mention agences',
        remove: () => this.patchFilters({ exclude_no_agencies_declared: false, offset: 0 }),
      });
    }
    if (f.max_samsar_score !== null) {
      const pct = Math.round((1 - f.max_samsar_score) * 100);
      chips.push({
        id: 'chip-trust',
        label: `Confiance ≥ ${pct} %`,
        remove: () => this.patchFilters({ max_samsar_score: null, offset: 0 }),
      });
    }
    if (f.freshness !== 'all') {
      const label = FRESHNESS_OPTIONS.find((x) => x.value === f.freshness)?.label ?? f.freshness;
      chips.push({
        id: 'chip-freshness',
        label,
        remove: () => this.patchFilters({ freshness: 'all', offset: 0 }),
      });
    }
    return chips;
  });

  constructor() {
    this.destroyRef.onDestroy(() => {
      if (this.searchTimer !== null) clearTimeout(this.searchTimer);
      if (this.toastTimer !== null) clearTimeout(this.toastTimer);
    });
  }

  ngOnInit(): void {
    const initial = this.parseFiltersFromParams(this.route.snapshot.queryParamMap);
    this.filters.set(initial);
    this.searchDraft.set(initial.q);
    this.loadFacets();
    this.loadLeads(initial);
  }

  protected onSearchInput(value: string): void {
    this.searchDraft.set(value);
    if (this.searchTimer !== null) clearTimeout(this.searchTimer);
    this.searchTimer = setTimeout(() => {
      this.patchFilters({ q: value, offset: 0 });
      this.searchTimer = null;
    }, 300);
  }

  protected clearSearch(): void {
    if (this.searchTimer !== null) clearTimeout(this.searchTimer);
    this.searchDraft.set('');
    this.patchFilters({ q: '', offset: 0 });
  }

  protected onSortChange(sort: LeadSortOption): void {
    this.patchFilters({ sort, offset: 0 });
  }

  protected onPageSizeChange(rawSize: string | number): void {
    const parsed = Number(rawSize);
    const limit = VALID_PAGE_SIZES.has(parsed) ? parsed : DEFAULT_FILTER_STATE.limit;
    this.patchFilters({ limit, offset: 0 });
  }

  protected goToPage(page: number): void {
    const clamped = Math.max(1, Math.min(this.totalPages(), page));
    const offset = (clamped - 1) * this.filters().limit;
    this.patchFilters({ offset });
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  protected patchFilters(patch: Partial<LeadFilterState>): void {
    const next: LeadFilterState = { ...this.filters(), ...patch };
    this.filters.set(next);
    this.syncUrl(next);
    this.loadLeads(next);
  }

  protected resetAllFilters(): void {
    if (this.searchTimer !== null) clearTimeout(this.searchTimer);
    this.searchDraft.set('');
    const next: LeadFilterState = {
      ...DEFAULT_FILTER_STATE,
      sort: this.filters().sort,
      limit: this.filters().limit,
    };
    this.filters.set(next);
    this.syncUrl(next);
    this.loadLeads(next);
  }

  protected retryLoad(): void {
    this.loadFacets();
    this.loadLeads(this.filters());
  }

  protected onLeadMutated(event: { action: 'flagged' | 'dnc' | 'suppressed'; message: string }): void {
    this.showToast(event.message);
    this.loadFacets();
    this.loadLeads(this.filters());
  }

  protected onClipIngested(res: SocialClipResponse): void {
    this.showToast(
      res.lead.status === 'PUBLISHED'
        ? 'Clip analysé et ajouté aux résultats particuliers.'
        : `Clip traité avec le statut ${res.lead.status}.`,
    );
    this.loadFacets();
    this.loadLeads(this.filters());
  }

  protected onBulkClipsIngested(res: BulkSocialClipResponse): void {
    this.showToast(
      `Lot importé : ${res.published} publiée(s) sur ${res.total}` +
        (res.suppressed_pro_or_samsar > 0
          ? `, ${res.suppressed_pro_or_samsar} samsar/agence bloqué(s)`
          : '') +
        '.',
    );
    this.loadFacets();
    this.loadLeads(this.filters());
  }

  private showToast(message: string): void {
    this.toast.set(message);
    if (this.toastTimer !== null) clearTimeout(this.toastTimer);
    this.toastTimer = setTimeout(() => {
      this.toast.set('');
      this.toastTimer = null;
    }, 4500);
  }

  private loadFacets(): void {
    this.leadsService.getFacets().subscribe({
      next: (data) => this.facets.set(data),
      error: () => {
        // Facets degrade gracefully; list endpoint reports primary error state.
      },
    });
  }

  private loadLeads(state: LeadFilterState): void {
    this.loading.set(true);
    this.errorMsg.set('');
    this.leadsService.searchLeads(state).subscribe({
      next: (res) => {
        this.leads.set(res.items);
        this.total.set(res.total);
        this.loading.set(false);
      },
      error: () => {
        this.errorMsg.set(
          'Impossible de joindre l’API Realescrape. Vérifiez que le serveur FastAPI est démarré sur le port 8000.',
        );
        this.loading.set(false);
      },
    });
  }

  private syncUrl(state: LeadFilterState): void {
    const qp: Params = {};
    if (state.q.trim()) qp['q'] = state.q.trim();
    if (state.governorate) qp['governorate'] = state.governorate;
    if (state.delegation) qp['delegation'] = state.delegation;
    if (state.transaction_types.length) qp['tx'] = state.transaction_types.join(',');
    if (state.property_types.length) qp['type'] = state.property_types.join(',');
    if (state.rooms_codes.length) qp['rooms'] = state.rooms_codes.join(',');
    if (state.min_price !== null) qp['min_price'] = state.min_price;
    if (state.max_price !== null) qp['max_price'] = state.max_price;
    if (state.min_surface !== null) qp['min_surface'] = state.min_surface;
    if (state.max_surface !== null) qp['max_surface'] = state.max_surface;
    if (state.sources.length) qp['source'] = state.sources.join(',');
    if (state.contact_modes.length) qp['contact'] = state.contact_modes.join(',');
    if (state.event_types.length) qp['event'] = state.event_types.join(',');
    if (state.features.length) qp['feature'] = state.features.join(',');
    if (state.has_price_drop) qp['price_drop'] = '1';
    if (state.multi_portal_only) qp['multi_portal'] = '1';
    if (state.exclude_no_agencies_declared) qp['excl_no_agencies'] = '1';
    if (state.max_samsar_score !== null) qp['max_samsar'] = state.max_samsar_score;
    if (state.freshness !== 'all') qp['freshness'] = state.freshness;
    if (state.sort !== DEFAULT_FILTER_STATE.sort) qp['sort'] = state.sort;
    if (state.limit !== DEFAULT_FILTER_STATE.limit) qp['limit'] = state.limit;
    if (state.offset > 0) qp['offset'] = state.offset;

    this.router.navigate([], {
      relativeTo: this.route,
      queryParams: qp,
      replaceUrl: true,
    });
  }

  private parseFiltersFromParams(map: ParamMap): LeadFilterState {
    const csv = (key: string): string[] =>
      (map.get(key) ?? '')
        .split(',')
        .map((x) => x.trim())
        .filter(Boolean);
    const num = (key: string): number | null => {
      const raw = map.get(key);
      if (raw === null || raw.trim() === '') return null;
      const n = Number(raw);
      return Number.isFinite(n) && n >= 0 ? n : null;
    };
    const rawSort = map.get('sort') as LeadSortOption | null;
    const rawFresh = map.get('freshness') as FreshnessOption | null;
    const rawLimit = num('limit');

    return {
      q: map.get('q') ?? '',
      governorate: map.get('governorate') ?? '',
      delegation: map.get('delegation') ?? '',
      transaction_types: csv('tx'),
      property_types: csv('type'),
      rooms_codes: csv('rooms'),
      min_price: num('min_price'),
      max_price: num('max_price'),
      min_surface: num('min_surface'),
      max_surface: num('max_surface'),
      sources: csv('source'),
      contact_modes: csv('contact'),
      event_types: csv('event'),
      features: csv('feature'),
      has_price_drop: map.get('price_drop') === '1',
      multi_portal_only: map.get('multi_portal') === '1',
      exclude_no_agencies_declared: map.get('excl_no_agencies') === '1',
      max_samsar_score: num('max_samsar'),
      freshness: rawFresh && VALID_FRESHNESS.has(rawFresh) ? rawFresh : 'all',
      sort: rawSort && VALID_SORTS.has(rawSort) ? rawSort : 'newest',
      limit: rawLimit && VALID_PAGE_SIZES.has(rawLimit) ? rawLimit : DEFAULT_FILTER_STATE.limit,
      offset: num('offset') ?? 0,
    };
  }
}
