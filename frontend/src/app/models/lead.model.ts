export type LeadSortOption =
  | 'newest'
  | 'oldest'
  | 'price_asc'
  | 'price_desc'
  | 'surface_desc'
  | 'surface_asc'
  | 'price_drop_desc'
  | 'samsar_score_asc';

export type FreshnessOption = 'all' | '24h' | '7d' | '30d';

export interface LeadItem {
  id: string;
  advertiser_id: string;
  advertiser_display_name: string | null;
  advertiser_classification: string;
  samsar_score: number;
  transaction_type: string;
  property_type: string;
  governorate: string | null;
  delegation: string | null;
  price_tnd: string | null;
  initial_price_tnd: string | null;
  last_price_drop_tnd: string | null;
  price_per_m2: string | null;
  surface_m2: string | null;
  rooms_code: string | null;
  contact_phone_e164: string | null;
  contact_handle: string | null;
  contact_mode: string;
  no_agencies_declared: boolean;
  title: string;
  description: string;
  primary_source_url: string | null;
  sources_seen: string[];
  source_listings_count: number;
  status: string;
  quarantine_reason: string | null;
  attributes: Record<string, unknown>;
  lifecycle_events: string[];
  thumbnail_url: string | null;
  source_published_at: string | null;
  first_seen_at: string;
  last_seen_at: string;
}

export interface LeadAdvertiserDetail {
  id: string;
  display_name: string | null;
  classification: string;
  samsar_score: number;
  classification_reasons: string[];
  distinct_properties_count: number;
  distinct_delegations_count: number;
  max_portal_ad_count: number;
  crowdsourced_samsar_flags: number;
  first_seen_at: string;
  last_seen_at: string;
}

export interface LeadSourceListing {
  id: string;
  source: string;
  external_id: string;
  source_url: string | null;
  listed_price_tnd: string | null;
  is_active: boolean;
  source_published_at: string | null;
  last_fetched_at: string;
}

export interface LeadPhoto {
  id: string;
  image_url: string;
}

export interface LeadLifecycleEvent {
  id: string;
  event_type: string;
  old_price_tnd: string | null;
  new_price_tnd: string | null;
  details: Record<string, unknown>;
  occurred_at: string;
}

export interface LeadDetail extends LeadItem {
  advertiser: LeadAdvertiserDetail;
  source_listings: LeadSourceListing[];
  photos: LeadPhoto[];
  events: LeadLifecycleEvent[];
}

export interface LeadsResponse {
  total: number;
  count: number;
  limit: number;
  offset: number;
  items: LeadItem[];
}

export interface FacetCount {
  value: string;
  count: number;
}

export interface GovernorateFacet {
  value: string;
  count: number;
  delegations: FacetCount[];
}

export interface LeadsFacets {
  total_published: number;
  governorates: GovernorateFacet[];
  transaction_types: FacetCount[];
  property_types: FacetCount[];
  rooms_codes: FacetCount[];
  sources: FacetCount[];
  contact_modes: FacetCount[];
  event_types: FacetCount[];
  features: FacetCount[];
  price_range: { min: string | null; max: string | null };
  surface_range: { min: string | null; max: string | null };
}

export interface LeadFilterState {
  q: string;
  governorate: string;
  delegation: string;
  transaction_types: string[];
  property_types: string[];
  rooms_codes: string[];
  min_price: number | null;
  max_price: number | null;
  min_surface: number | null;
  max_surface: number | null;
  sources: string[];
  contact_modes: string[];
  event_types: string[];
  features: string[];
  has_price_drop: boolean;
  multi_portal_only: boolean;
  exclude_no_agencies_declared: boolean;
  max_samsar_score: number | null;
  freshness: FreshnessOption;
  sort: LeadSortOption;
  limit: number;
  offset: number;
}

export interface SocialClipPayload {
  source: 'fb_marketplace' | 'fb_group';
  external_id?: string;
  post_url?: string;
  title?: string;
  raw_text: string;
  phone?: string;
  seller_handle?: string;
  seller_name?: string;
  group_name?: string;
}

export interface SocialClipResponse {
  artifact_id: string;
  events_emitted: string[];
  merged_cross_portal: boolean;
  stale_skipped: boolean;
  lead: LeadItem;
}

export interface BulkSocialClipResponse {
  total: number;
  published: number;
  suppressed_pro_or_samsar: number;
  suppressed_dnc: number;
  quarantined: number;
  merged_cross_portal: number;
  items: SocialClipResponse[];
}

export interface SamsarFlagResponse {
  advertiser_id: string;
  classification: string;
  samsar_score: number;
  crowdsourced_samsar_flags: number;
  reasons: string[];
}

export interface DncResponse {
  id: string;
  identity_type: 'PHONE_E164' | 'PLATFORM_HANDLE';
  identity_value: string;
  suppressed_properties: number;
}

export const DEFAULT_FILTER_STATE: LeadFilterState = {
  q: '',
  governorate: '',
  delegation: '',
  transaction_types: [],
  property_types: [],
  rooms_codes: [],
  min_price: null,
  max_price: null,
  min_surface: null,
  max_surface: null,
  sources: [],
  contact_modes: [],
  event_types: [],
  features: [],
  has_price_drop: false,
  multi_portal_only: false,
  exclude_no_agencies_declared: false,
  max_samsar_score: null,
  freshness: 'all',
  sort: 'newest',
  limit: 24,
  offset: 0,
};

export const TUNISIAN_GOVERNORATES: readonly string[] = [
  'Ariana',
  'Béja',
  'Ben Arous',
  'Bizerte',
  'Gabès',
  'Gafsa',
  'Jendouba',
  'Kairouan',
  'Kasserine',
  'Kébili',
  'Le Kef',
  'Mahdia',
  'Manouba',
  'Médenine',
  'Monastir',
  'Nabeul',
  'Sfax',
  'Sidi Bouzid',
  'Siliana',
  'Sousse',
  'Tataouine',
  'Tozeur',
  'Tunis',
  'Zaghouan',
];

export const ROOMS_OPTIONS: readonly string[] = ['S+0', 'S+1', 'S+2', 'S+3', 'S+4', 'S+5', 'S+6'];

export const TRANSACTION_LABELS: Record<string, string> = {
  SALE: 'Vente',
  RENT: 'Location',
  SHORT_RENT: 'Courte durée',
};

export const PROPERTY_TYPE_LABELS: Record<string, string> = {
  APARTMENT: 'Appartement',
  VILLA_HOUSE: 'Villa / Maison',
  LAND_FARM: 'Terrain / Ferme',
  OFFICE: 'Bureau',
  COMMERCIAL: 'Commercial',
  OTHER: 'Autre',
};

export const SOURCE_LABELS: Record<string, string> = {
  tayara: 'Tayara',
  mubawab: 'Mubawab',
  menzili: 'Menzili',
  tunisie_annonce: 'Tunisie-Annonce',
  afariat: 'Afariat',
  fb_marketplace: 'FB Marketplace',
  fb_group: 'FB Groupes',
  fb_lead_webhook: 'FB Lead Webhook',
};

export const CONTACT_MODE_LABELS: Record<string, string> = {
  PHONE: 'Téléphone direct',
  INBOX_ONLY: 'Inbox / MP',
  SOURCE_URL_FALLBACK: 'Via l’annonce',
};

export const EVENT_TYPE_LABELS: Record<string, string> = {
  NEW_OWNER_LEAD: 'Nouveau bien',
  PRICE_DROP: 'Baisse de prix',
  RELISTED: 'Remis en vente',
  STALE_UNSOLD: 'Invendu > 21 j',
  REMOVED: 'Retiré',
};

export const FEATURE_LABELS: Record<string, string> = {
  titre_bleu: 'Titre bleu',
  elevator: 'Ascenseur',
  central_heating: 'Chauffage central',
  air_conditioning: 'Climatisation',
  pool: 'Piscine',
};

export const FRESHNESS_OPTIONS: readonly { value: FreshnessOption; label: string }[] = [
  { value: 'all', label: 'Toute période' },
  { value: '24h', label: 'Dernières 24 h' },
  { value: '7d', label: '7 derniers jours' },
  { value: '30d', label: '30 derniers jours' },
];

export const SORT_OPTIONS: readonly { value: LeadSortOption; label: string }[] = [
  { value: 'newest', label: 'Plus récentes' },
  { value: 'oldest', label: 'Plus anciennes' },
  { value: 'price_asc', label: 'Prix croissant' },
  { value: 'price_desc', label: 'Prix décroissant' },
  { value: 'surface_desc', label: 'Plus grande surface' },
  { value: 'surface_asc', label: 'Plus petite surface' },
  { value: 'price_drop_desc', label: 'Plus forte baisse' },
  { value: 'samsar_score_asc', label: 'Confiance Particulier' },
];
