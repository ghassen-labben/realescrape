import { Component, HostListener, computed, inject, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';

import {
  BulkSocialClipResponse,
  SocialClipPayload,
  SocialClipResponse,
} from '../../models/lead.model';
import { LeadsService } from '../../services/leads.service';

const MAX_BULK_CLIPS = 50;

@Component({
  selector: 'app-social-clip-drawer',
  imports: [FormsModule],
  templateUrl: './social-clip-drawer.html',
  styleUrl: './social-clip-drawer.css',
})
export class SocialClipDrawer {
  private readonly leadsService = inject(LeadsService);

  readonly closed = output<void>();
  readonly clipIngested = output<SocialClipResponse>();
  readonly bulkIngested = output<BulkSocialClipResponse>();

  protected readonly mode = signal<'single' | 'bulk'>('single');
  protected readonly source = signal<'fb_marketplace' | 'fb_group'>('fb_group');
  protected readonly title = signal('');
  protected readonly postUrl = signal('');
  protected readonly rawText = signal('');
  protected readonly phone = signal('');
  protected readonly sellerHandle = signal('');
  protected readonly sellerName = signal('');
  protected readonly groupName = signal('');

  protected readonly bulkText = signal('');
  protected readonly maxBulkClips = MAX_BULK_CLIPS;

  protected readonly busy = signal(false);
  protected readonly errorMsg = signal('');
  protected readonly result = signal<SocialClipResponse | null>(null);
  protected readonly bulkResult = signal<BulkSocialClipResponse | null>(null);

  protected readonly parsedBulkInfo = computed<{ clips: SocialClipPayload[]; error: string }>(() => {
    const raw = this.bulkText().trim();
    if (!raw) {
      return { clips: [], error: '' };
    }
    const defaultSource = this.source();
    const defaultGroup = this.groupName().trim() || undefined;

    if (raw.startsWith('[')) {
      try {
        const parsed = JSON.parse(raw);
        if (!Array.isArray(parsed)) {
          return { clips: [], error: 'Le JSON doit être un tableau d’objets.' };
        }
        const clips: SocialClipPayload[] = [];
        for (const entry of parsed) {
          if (!entry || typeof entry !== 'object') {
            return { clips: [], error: 'Chaque entrée JSON doit être un objet.' };
          }
          const text = String(entry.raw_text ?? entry.description ?? '').trim();
          if (!text) continue;
          const src =
            entry.source === 'fb_marketplace' || entry.source === 'fb_group'
              ? entry.source
              : defaultSource;
          clips.push({
            source: src,
            raw_text: text,
            title: entry.title ? String(entry.title).trim() : undefined,
            post_url: entry.post_url ? String(entry.post_url).trim() : undefined,
            phone: entry.phone ? String(entry.phone).trim() : undefined,
            seller_handle: entry.seller_handle ? String(entry.seller_handle).trim() : undefined,
            seller_name: entry.seller_name ? String(entry.seller_name).trim() : undefined,
            group_name: entry.group_name ? String(entry.group_name).trim() : defaultGroup,
          });
        }
        return { clips, error: '' };
      } catch {
        return { clips: [], error: 'JSON invalide. Vérifiez la syntaxe du tableau.' };
      }
    }

    const blocks = raw
      .split(/^\s*---+\s*$/m)
      .map((b) => b.trim())
      .filter(Boolean);
    const clips: SocialClipPayload[] = blocks.map((block) => ({
      source: defaultSource,
      raw_text: block,
      group_name: defaultSource === 'fb_group' ? defaultGroup : undefined,
    }));
    return { clips, error: '' };
  });

  @HostListener('document:keydown.escape')
  onEscape(): void {
    this.closed.emit();
  }

  protected onBackdropClick(event: MouseEvent): void {
    if (event.target === event.currentTarget) {
      this.closed.emit();
    }
  }

  protected setMode(nextMode: 'single' | 'bulk'): void {
    this.mode.set(nextMode);
    this.errorMsg.set('');
    if (nextMode === 'bulk' && !this.bulkText().trim()) {
      this.source.set('fb_marketplace');
    }
  }

  protected submit(): void {
    if (this.mode() === 'bulk') {
      this.submitBulk();
      return;
    }
    const text = this.rawText().trim();
    if (!text) {
      this.errorMsg.set('Collez le texte de l’annonce avant d’analyser.');
      return;
    }
    this.busy.set(true);
    this.errorMsg.set('');
    this.result.set(null);

    this.leadsService
      .submitSocialClip({
        source: this.source(),
        title: this.title().trim() || undefined,
        post_url: this.postUrl().trim() || undefined,
        raw_text: text,
        phone: this.phone().trim() || undefined,
        seller_handle: this.sellerHandle().trim() || undefined,
        seller_name: this.sellerName().trim() || undefined,
        group_name: this.groupName().trim() || undefined,
      })
      .subscribe({
        next: (res) => {
          this.busy.set(false);
          this.result.set(res);
          this.clipIngested.emit(res);
        },
        error: (err) => {
          this.busy.set(false);
          this.errorMsg.set(err?.error?.detail || 'Impossible d’analyser ce clip social.');
        },
      });
  }

  private submitBulk(): void {
    const info = this.parsedBulkInfo();
    if (info.error) {
      this.errorMsg.set(info.error);
      return;
    }
    if (info.clips.length === 0) {
      this.errorMsg.set('Collez au moins une annonce (séparées par ---) ou un tableau JSON.');
      return;
    }
    if (info.clips.length > MAX_BULK_CLIPS) {
      this.errorMsg.set(`Maximum ${MAX_BULK_CLIPS} annonces par lot.`);
      return;
    }
    this.busy.set(true);
    this.errorMsg.set('');
    this.bulkResult.set(null);

    this.leadsService.submitSocialClipsBulk(info.clips).subscribe({
      next: (res) => {
        this.busy.set(false);
        this.bulkResult.set(res);
        this.bulkIngested.emit(res);
      },
      error: (err) => {
        this.busy.set(false);
        this.errorMsg.set(err?.error?.detail || 'Impossible d’importer ce lot.');
      },
    });
  }

  protected formatLeadLocation(delegation: string | null, governorate: string | null): string {
    return [delegation, governorate].filter((v): v is string => Boolean(v)).join(', ');
  }

  protected resetForm(): void {
    this.title.set('');
    this.postUrl.set('');
    this.rawText.set('');
    this.phone.set('');
    this.sellerHandle.set('');
    this.sellerName.set('');
    this.groupName.set('');
    this.bulkText.set('');
    this.result.set(null);
    this.bulkResult.set(null);
    this.errorMsg.set('');
  }
}
