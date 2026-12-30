import type { APIRoute } from 'astro';
import { getPublishedBlogPosts } from '../../data/blog';
import { buildBlogRssXml } from '../../lib/rss';

export const GET: APIRoute = ({ site }) => {
  const xml = buildBlogRssXml(getPublishedBlogPosts(), { site });
  return new Response(xml, {
    headers: {
      'Content-Type': 'application/rss+xml; charset=utf-8',
    },
  });
};
