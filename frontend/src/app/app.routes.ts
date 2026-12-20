import { Routes } from '@angular/router';

import { LeadsSearchPage } from './pages/leads-search/leads-search';

export const routes: Routes = [
  { path: '', component: LeadsSearchPage },
  { path: '**', redirectTo: '' },
];
