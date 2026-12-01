import { Component } from '@angular/core';
import { RouterLink } from '@angular/router';
import { SiteNav } from '../site-nav/site-nav';
import { RESUME } from '../resume';

/** A project shown as a card, with a screenshot from public/projects. */
interface Project {
  path: string;
  title: string;
  description: string;
  image: string;
  live: boolean;
}

/**
 * None for now: the project pages are off the live site until each data provider's terms are
 * known to allow them (and their screenshots).
 */
const PROJECTS: Project[] = [];

@Component({
  imports: [RouterLink, SiteNav],
  selector: 'app-resume-page',
  styleUrl: './resume-page.css',
  templateUrl: './resume-page.html',
})
export class ResumePage {
  protected readonly projects = PROJECTS;
  protected readonly resume = RESUME;
  protected readonly year = new Date().getFullYear();
}
