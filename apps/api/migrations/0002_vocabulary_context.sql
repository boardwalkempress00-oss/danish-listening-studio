-- Sentence context of a vocabulary entry: the Danish segment text the word was saved from and
-- the machine translation shown with it. `english` remains the learner's own meaning.
ALTER TABLE vocabulary ADD COLUMN context_da TEXT;
ALTER TABLE vocabulary ADD COLUMN context_en TEXT;
