# Cat Studio

Makes new AI photos of your cat every morning from your own reference shots,
lets you approve them from the Home Assistant sidebar, and posts approved
photos to Instagram on a schedule.

## How it works

1. At **Generate time** (default 06:00) the app writes fresh scene ideas and
   captions with a Gemini text model, renders each scene with a Gemini image
   model using your reference photos, and notifies your phone.
2. Open **Cat Studio** in the sidebar. For each photo: **Add to queue**,
   **New take** (same scene, new image) or **Remove**. Captions and hashtags
   are editable before you approve.
3. Approved photos post in queue order, one per **Post time** (default 09:00
   and 18:00), while **Posting enabled** is on. An empty queue at a post time
   sends a notification and posts nothing.

About one photo in every **Golden hour every** gets golden-hour light; the
rest rotate through window light, lamp light, daylight, dusk and sunset.

`sensor.cat_studio_queue` reports the queue length, with the next post time
and caption, the number awaiting review and the last post's link as attributes.

## Setup

### Gemini

Create a key at aistudio.google.com/apikey. Image models need billing on the
key's Google Cloud project; the free tier allows none. Paste it into
**Gemini API key**.

### Reference photos

Upload 5-10 clear photos of your cat on the page under **Reference photos**.
Every image is made from all of them. Describe the cat's markings in **Cat
description** so the model keeps them, e.g. which side a patch is on.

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
