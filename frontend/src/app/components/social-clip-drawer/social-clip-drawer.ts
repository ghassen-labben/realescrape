import { Component, HostListener, inject, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';

import { SocialClipResponse } from '../../models/lead.model';
import { LeadsService } from '../../services/leads.service';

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

  protected readonly source = signal<'fb_marketplace' | 'fb_group'>('fb_group');
  protected readonly title = signal('');
  protected readonly postUrl = signal('');
  protected readonly rawText = signal('');
  protected readonly phone = signal('');
  protected readonly sellerHandle = signal('');
  protected readonly sellerName = signal('');
  protected readonly groupName = signal('');

  protected readonly busy = signal(false);
  protected readonly errorMsg = signal('');
  protected readonly result = signal<SocialClipResponse | null>(null);

  @HostListener('document:keydown.escape')
  onEscape(): void {
    this.closed.emit();
  }

  protected onBackdropClick(event: MouseEvent): void {
    if (event.target === event.currentTarget) {
      this.closed.emit();
    }
  }

  protected submit(): void {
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
    this.result.set(null);
    this.errorMsg.set('');
  }
}
