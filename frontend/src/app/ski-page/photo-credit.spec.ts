import { TestBed } from '@angular/core/testing';
import { licenseUrl, PhotoCredit, ResortPhoto } from './photo-credit';
import { SKI_RESORTS } from './ski-page';

function render(photo: ResortPhoto): HTMLElement {
  const fixture = TestBed.createComponent(PhotoCredit);
  fixture.componentRef.setInput('photo', photo);
  fixture.detectChanges();
  return fixture.nativeElement;
}

describe('PhotoCredit', () => {
  it('links Creative Commons licences to their deeds', () => {
    expect(licenseUrl('CC BY 2.0')).toBe('https://creativecommons.org/licenses/by/2.0/');
    expect(licenseUrl('CC BY-SA 4.0')).toBe('https://creativecommons.org/licenses/by-sa/4.0/');
    expect(licenseUrl('Public domain')).toBeNull();
  });

  it('credits the author, source and licence of every Creative Commons resort photo', () => {
    const photos = SKI_RESORTS.flatMap((r) => (r.photo ? [r.photo] : []));
    expect(photos.length).toBe(SKI_RESORTS.length);
    for (const photo of photos.filter((p) => p.license !== 'Public domain')) {
      const el = render(photo);
      const links = [...el.querySelectorAll('a')].map((a) => [a.textContent?.trim(), a.getAttribute('href')]);
      expect(links).toEqual([[photo.author, photo.page], [photo.license, licenseUrl(photo.license)]]);
      expect(licenseUrl(photo.license)).not.toBeNull();
    }
  });

  it('names public-domain photos without a licence link', () => {
    const el = render({ src: 'x.jpg', page: 'https://commons.wikimedia.org/wiki/File:X.jpg', author: 'Someone', license: 'Public domain' });
    expect(el.querySelectorAll('a').length).toBe(1);
    expect(el.textContent).toContain('Public domain');
  });
});
