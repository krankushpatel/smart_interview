import { Component, OnInit, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { HttpClient } from '@angular/common/http';
import { RouterOutlet } from '@angular/router';
import { BrandService } from './services/brand.service';
import { ProctorEngineService } from './services/proctor-engine.service';
import { ThemeService } from './services/theme.service';
import { NavbarComponent } from './components/navbar/navbar.component';

@Component({
  selector: 'app-root',
  standalone: true,
  imports: [CommonModule, RouterOutlet, NavbarComponent],
  template: `
    <app-navbar *ngIf="!proctor.examUiLocked"></app-navbar>
    <main class="app-main">
      <router-outlet></router-outlet>
    </main>
  `,
})
export class AppComponent implements OnInit {
  private brand = inject(BrandService);
  private http = inject(HttpClient);
  private theme = inject(ThemeService);
  readonly proctor = inject(ProctorEngineService);

  ngOnInit(): void {
    this.brand.applyDocumentBranding();
    this.theme.init();
    void this.brand.syncFromServer(this.http);
  }
}
