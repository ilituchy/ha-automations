# Cat Studio

Picks photos of your cat from your own library every morning, polishes their
lighting and tone with AI, lets you approve them from the Home Assistant
sidebar, and posts approved photos to Instagram on a schedule.

## How it works

1. At **Generate time** (default 06:00) the app picks unused photos from your
   library, leaving out near-duplicates and the blurriest shots, and never
   using a photo twice. A Gemini image model re-grades each one's lighting,
   exposure and color only, a Gemini text model writes a caption from what is
   in the photo, and your phone is notified.
2. Open **Cat Studio** in the sidebar. Each card shows the edit with your
   original beside it. **Add to queue**, **Use original** / **Use edit**,
   **New edit** (a different grade) or **Remove**. Captions and hashtags are
   editable before you approve.
3. Approved photos post in queue order, one per **Post time** (default 09:00
   and 18:00), while **Posting enabled** is on. An empty queue at a post time
   sends a notification and posts nothing.

About one photo in every **Golden hour every** gets a warm golden-hour grade;
the rest rotate through bright and airy, cozy film, moody and crisp daylight.

**Post source** can also be `ai` (generated scenes from the reference photos)
or `mix` (your photos, with one generated scene in every **AI scene every**).

`sensor.cat_studio_queue` reports the queue length, with the next post time
and caption, the number awaiting review and the last post's link as attributes.

## Setup

### Gemini

Create a key at aistudio.google.com/apikey. Image models need billing on the
key's Google Cloud project; the free tier allows none. Paste it into
**Gemini API key**.

### Your photos

Add photos under **Your photos** on the page, as many as you like. Export
them from Apple Photos as JPEG (HEIC is not read). They are stored at up to
2048 px on the long side.

### Reference photos (AI scenes only)

For `ai` or `mix`, upload 5-10 clear photos of your cat under **Reference
photos**, and describe the cat's markings in **Cat description**, e.g. which
side a patch is on.

### Instagram

Posting uses the official Instagram API with Instagram Login, which needs a
professional (Creator or Business) account.

1. At developers.facebook.com create an app (type **Business**) and add the
   **Instagram** product, "API setup with Instagram login".
2. Under **Generate access tokens**, add your Instagram account and generate a
   token. It needs `instagram_business_basic` and
   `instagram_business_content_publish`.
3. Paste the token into **Instagram access token** and the account's numeric
   id (shown next to it) into **Instagram user ID**.

The token is refreshed weekly by the app, so it does not lapse after 60 days
as long as the app keeps running.

### Image hosting

Instagram downloads each image from a public URL, and Home Assistant has none
of its own. Just before posting, the image is committed to a public GitHub
repository.

1. Create an empty public repository, e.g. `you/cat-posts`, with a README so
   it has a `main` branch.
2. Create a fine-grained personal access token limited to that repository
   with **Contents: Read and write**.
3. Fill in **GitHub repo** (`owner/name`) and **GitHub token**.

Then turn on **Posting enabled**.
