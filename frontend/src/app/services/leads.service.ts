import { HttpClient, HttpParameterCodec, HttpParams } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { Observable } from 'rxjs';

import { environment } from '../../environments/environment';
import {
  BulkSocialClipResponse,
  DncResponse,
  LeadDetail,
  LeadFilterState,
  LeadsFacets,
  LeadsResponse,
  SamsarFlagResponse,
  SocialClipPayload,
  SocialClipResponse,
} from '../models/lead.model';
import { computeFirstSeenAfterIso } from '../utils/formatters';

class StrictUrlEncodingCodec implements HttpParameterCodec {
  encodeKey(key: string): string {
    return encodeURIComponent(key);
  }
  encodeValue(value: string): string {
    return encodeURIComponent(value);
  }
  decodeKey(key: string): string {
    return decodeURIComponent(key);
  }
  decodeValue(value: string): string {
    return decodeURIComponent(value);
  }
}

@Injectable({ providedIn: 'root' })
export class LeadsService {
  private readonly http = inject(HttpClient);
  private readonly baseUrl = environment.apiBaseUrl;
  private readonly codec = new StrictUrlEncodingCodec();

  searchLeads(filters: LeadFilterState): Observable<LeadsResponse> {
    let params = new HttpParams({ encoder: this.codec })
      .set('sort', filters.sort)
      .set('limit', String(filters.limit))
      .set('offset', String(filters.offset));

    const trimmedQ = filters.q.trim();
    if (trimmedQ) {
      params = params.set('q', trimmedQ);
    }
    if (filters.governorate) {
      params = params.set('governorate', filters.governorate);
    }
    if (filters.delegation) {
      params = params.set('delegation', filters.delegation);
    }
    for (const tx of filters.transaction_types) {
      params = params.append('transaction_type', tx);
    }
    for (const pt of filters.property_types) {
      params = params.append('property_type', pt);
    }
    for (const room of filters.rooms_codes) {
      params = params.append('rooms_code', room);
    }
    if (filters.min_price !== null && Number.isFinite(filters.min_price)) {
      params = params.set('min_price', String(filters.min_price));
    }
    if (filters.max_price !== null && Number.isFinite(filters.max_price)) {
      params = params.set('max_price', String(filters.max_price));
    }
    if (filters.min_surface !== null && Number.isFinite(filters.min_surface)) {
      params = params.set('min_surface', String(filters.min_surface));
    }
    if (filters.max_surface !== null && Number.isFinite(filters.max_surface)) {
      params = params.set('max_surface', String(filters.max_surface));
    }
    for (const src of filters.sources) {
      params = params.append('source', src);
    }
    for (const cm of filters.contact_modes) {
      params = params.append('contact_mode', cm);
    }
    for (const ev of filters.event_types) {
      params = params.append('event_type', ev);
    }
    for (const feat of filters.features) {
      params = params.append('feature', feat);
    }
    if (filters.has_price_drop) {
      params = params.set('has_price_drop', 'true');
    }
    if (filters.multi_portal_only) {
      params = params.set('multi_portal_only', 'true');
    }
    if (filters.exclude_no_agencies_declared) {
      params = params.set('exclude_no_agencies_declared', 'true');
    }
    if (filters.max_samsar_score !== null && Number.isFinite(filters.max_samsar_score)) {
      params = params.set('max_samsar_score', String(filters.max_samsar_score));
    }
    const firstSeenAfter = computeFirstSeenAfterIso(filters.freshness);
    if (firstSeenAfter) {
      params = params.set('first_seen_after', firstSeenAfter);
    }

    return this.http.get<LeadsResponse>(`${this.baseUrl}/leads`, { params });
  }

  getFacets(): Observable<LeadsFacets> {
    return this.http.get<LeadsFacets>(`${this.baseUrl}/leads/facets`);
  }

  getLeadDetail(propertyId: string): Observable<LeadDetail> {
    return this.http.get<LeadDetail>(`${this.baseUrl}/leads/${encodeURIComponent(propertyId)}`);
  }

  flagSamsar(
    advertiserId: string,
    agencyId: string,
    notes?: string,
  ): Observable<SamsarFlagResponse> {
    return this.http.post<SamsarFlagResponse>(
      `${this.baseUrl}/advertisers/${encodeURIComponent(advertiserId)}/flag-samsar`,
      { agency_id: agencyId.trim(), notes: notes?.trim() || null },
    );
  }

  registerDnc(
    identityType: 'PHONE_E164' | 'PLATFORM_HANDLE',
    identityValue: string,
    reason = 'INPDP opt-out',
  ): Observable<DncResponse> {
    return this.http.post<DncResponse>(`${this.baseUrl}/compliance/dnc`, {
      identity_type: identityType,
      identity_value: identityValue.trim(),
      reason: reason.trim() || 'INPDP opt-out',
    });
  }

  submitSocialClip(payload: SocialClipPayload): Observable<SocialClipResponse> {
    return this.http.post<SocialClipResponse>(`${this.baseUrl}/intake/social-clip`, payload);
  }

  submitSocialClipsBulk(clips: SocialClipPayload[]): Observable<BulkSocialClipResponse> {
    return this.http.post<BulkSocialClipResponse>(`${this.baseUrl}/intake/social-clip/bulk`, {
      clips,
    });
  }
}
