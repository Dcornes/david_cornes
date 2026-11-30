import { Component } from '@angular/core';
import { RouterLink } from '@angular/router';
import { SiteNav } from '../site-nav/site-nav';
import { RESUME } from '../resume';

/** The projects shown as cards on the home page (screenshots in public/projects). */
const PROJECTS = [
  {
    path: '/markets',
    title: 'Live markets',
    description: 'Bitcoin and Ether prices streaming from several exchanges, compared live, with crossed markets flagged.',
    image: '/projects/markets.jpg',
    live: true,
  },
  {
    path: '/predictions',
    title: 'Prediction markets',
    description: "This week's most traded NFL games on Kalshi and Polymarket, side by side over websockets.",
    image: '/projects/predictions.jpg',
    live: true,
  },
  {
    path: '/ski',
    title: 'Ski Stats',
    description: 'Snow reports, webcams and 3D maps of where I ski on powder days, from my Strava laps.',
    image: '/projects/ski.jpg',
    live: false,
  },
];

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
  protected readonly phoneHref = 'tel:+1' + RESUME.phone.replace(/\D/g, '');
}
