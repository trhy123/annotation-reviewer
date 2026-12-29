# B From video to verified edits

[Return to the main contents](00_Annotation_Reviewer_User_Manual.md)

## B.1 Choose a starting point

This 432-frame clip runs at 50 frames per second. Check whether a brief classification error also breaks a track. Run the detector or start from the original inference database. Track IDs may differ between runs. Use position and motion to identify the same animal.

Open the video under **File → Video**. For a new run, check the classes and image size under **Inference → Model**. Set the output directory in **Control** and start the job. If you already have the predictions, open the original SQLite file in the **Annotation** row.

![Fig B-1](../figures/Fig_B-1_model.png)\
*Fig B-1 Check the input size and classes after loading the detector. This model distinguishes bees and hornets.*

## B.2 Identify the individual across frames

Go to frame 416, point at the hornet and use `Ctrl` + wheel to zoom. Release `Ctrl` and step through frames 416 to 420. The hornet is 326 in frames 416, 418 and 420. The intervening frames label it as bees 329 and 330. Bee 5 on its right is a separate individual.

![Fig B-2](../figures/Fig_B-2_classification.png)\
*Fig B-2 On the left, hornet 326 in frame 416. On the right, the same insect is labeled bee 329 in frame 417.*

## B.3 Correct the class and reconnect the track

1. Select the misclassified object in frame 417. Check all observations in **IDs**. IDs 329 and 330 each occur in only one frame, so each correction can cover all frames of its ID.
2. Under **Edit → Box**, set **Change class** to `hornet` and click **Change**. Choose **Apply on all** if offered. This changes only the class of the selected ID.
3. Confirm that no other object uses 326 in the same frame. Use **ID → Change ID** to assign 326. Correct 329 and 330 separately.

**Scope**　Use **All frames** for an entire track and leave **All IDs** off. If an ID changes identity, restrict the correction to the affected **Range**.

![Fig B-3](../figures/Fig_B-3_corrected.png)\
*Fig B-3 Changing the class leaves ID 329 in place on the left. After changing the ID and reopening the saved copy, frame 417 shows hornet 326 on the right.*

## B.4 Save and verify

Use **Save as** to create a working copy. Close and reopen the video with the copy, then check that frames 416 through 420 all show hornet 326. Continue in **IDs** by checking each track’s endpoints, gaps, duplicate records and crossings. Leave the full clip unverified until that review is complete.

**Full-clip review**　Sort the ID table by first and last frame. Check tracks that start or end inside the clip, comparing neighboring objects before and after each break. Merge only confirmed continuations. Check same-frame duplicates and identity switches at crossings. Preserve actual entries and exits and leave motion outside the image unmarked.
