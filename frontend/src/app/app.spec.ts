import { TestBed } from '@angular/core/testing';
import { provideHttpClient } from '@angular/common/http';
import { provideRouter } from '@angular/router';

import { App } from './app';
import { formatPriceTnd, maskPhone, trustPercentFromSamsarScore } from './utils/formatters';

describe('App', () => {
  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [App],
      providers: [provideRouter([]), provideHttpClient()],
    }).compileComponents();
  });

  it('should create the app', () => {
    const fixture = TestBed.createComponent(App);
    const app = fixture.componentInstance;
    expect(app).toBeTruthy();
  });

  it('should format Tunisian prices, masked phones, and FSBO trust scores', () => {
    expect(formatPriceTnd('320000.00', 'SALE')).toContain('TND');
    expect(formatPriceTnd('1800.00', 'RENT')).toContain('/ mois');
    expect(maskPhone('+21620111222')).toBe('+216 20 ••• •22');
    expect(trustPercentFromSamsarScore(0.15)).toBe(85);
    expect(trustPercentFromSamsarScore(1.5)).toBe(0);
  });
});
