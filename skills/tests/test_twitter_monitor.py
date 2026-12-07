"""Tests for twitter_monitor skill."""
from __future__ import annotations

import pytest

from skills.network.twitter_monitor import (
    _normalize, score_tweet, filter_tweets,
    TwitterMonitorInput, TwitterMonitorOutput,
    run, to_dict, from_dict,
)


MOCK_TWEETS = [
    {"id": "1", "url": "https://x.com/1", "rawContent": "Excited about the new LLM release! Check this out https://t.co/xxx #AI",
     "likeCount": 100, "retweetCount": 50, "replyCount": 10, "lang": "en", "user": {"username": "user1"},
     "retweetedTweet": False, "inReplyToTweetId": None},
    {"id": "2", "url": "https://x.com/2", "content": "dm me for follow back! 💰🚀🚀",
     "likeCount": 5, "retweetCount": 1, "replyCount": 0, "lang": "en",
     "user": {"username": "user2"}, "retweetedTweet": False, "inReplyToTweetId": None},
    {"id": "3", "url": "https://x.com/3", "text": "A", "likeCount": 0, "retweetCount": 0, "replyCount": 0,
     "lang": "en", "user": {"username": "user3"}, "retweetedTweet": False, "inReplyToTweetId": None},
    {"id": "4", "url": "https://x.com/4", "text": "This arxiv paper is amazing!",
     "likeCount": 500, "retweetCount": 200, "replyCount": 50, "lang": "en",
     "user": {"username": "user4"}, "retweetedTweet": True, "inReplyToTweetId": None},
]


class TestNormalize:
    def test_extracts_all_fields(self):
        raw = {"id": "123", "url": "https://x.com/123", "rawContent": "Hello",
               "likeCount": 10, "retweetCount": 5, "replyCount": 2, "lang": "en",
               "user": {"username": "test"}, "retweetedTweet": False, "inReplyToTweetId": None}
        n = _normalize(raw, "twscrape")
        assert n["id"] == "123"
        assert n["text"] == "Hello"
        assert n["likes"] == 10
        assert n["backend"] == "twscrape"


class TestScoreTweet:
    def test_spam_dm_me_returns_neg_inf(self):
        t = {"text": "dm me for promo", "likes": 100, "retweets": 10, "replies": 0, "lang": "en"}
        assert score_tweet(t) == float("-inf")

    def test_giveaway_returns_neg_inf(self):
        t = {"text": "Giveaway! RT to win", "likes": 10, "retweets": 1, "replies": 0, "lang": "en"}
        assert score_tweet(t) == float("-inf")

    def test_short_text_returns_neg_inf(self):
        t = {"text": "Hi", "likes": 100, "retweets": 10, "replies": 0, "lang": "en"}
        assert score_tweet(t) == float("-inf")

    def test_emoji_only_returns_neg_inf(self):
        t = {"text": "🚀💰🔥", "likes": 10, "retweets": 1, "replies": 0, "lang": "en"}
        assert score_tweet(t) == float("-inf")

    def test_boost_keyword_adds_score(self):
        t1 = {"text": "arxiv paper released", "likes": 10, "retweets": 1, "replies": 0, "lang": "en"}
        t2 = {"text": "random post", "likes": 10, "retweets": 1, "replies": 0, "lang": "en"}
        s1 = score_tweet(t1, boost_keywords=["arxiv"], min_text_len=5)
        s2 = score_tweet(t2, boost_keywords=["arxiv"], min_text_len=5)
        assert s1 > s2

    def test_engagement_affects_score(self):
        t1 = {"text": "legitimate tweet here content", "likes": 10, "retweets": 5, "replies": 2, "lang": "en"}
        t2 = {"text": "legitimate tweet here content", "likes": 1000, "retweets": 500, "replies": 200, "lang": "en"}
        assert score_tweet(t2, min_text_len=5) > score_tweet(t1, min_text_len=5)

    def test_retweet_flagged(self):
        t = {"text": "I retweeted this important update news", "likes": 10, "retweets": 1, "replies": 0,
             "lang": "en", "is_retweet": True}
        assert score_tweet(t) > float("-inf")


class TestFilterTweets:
    def test_filters_spam(self):
        tweets = [
            {"text": "dm me for promo", "likes": 100, "retweets": 10, "replies": 0, "lang": "en"},
            {"text": "legitimate tweet with content here", "likes": 10, "retweets": 1, "replies": 0, "lang": "en"},
        ]
        result = filter_tweets(tweets)
        assert len(result) == 1
        assert "dm me" not in result[0]["text"]

    def test_sorts_by_score(self):
        tweets = [
            {"text": "low engagement tweet with more content here", "likes": 1, "retweets": 0, "replies": 0, "lang": "en"},
            {"text": "high engagement tweet with content here", "likes": 1000, "retweets": 500, "replies": 0, "lang": "en"},
        ]
        result = filter_tweets(tweets)
        assert result[0]["likes"] == 1000

    def test_top_n_limits(self):
        tweets = [{"text": f"tweet {i} with sufficient content length", "likes": i, "retweets": 0, "replies": 0, "lang": "en"}
                  for i in range(20)]
        result = filter_tweets(tweets, top_n=5)
        assert len(result) == 5


class TestSerialization:
    def test_to_dict(self):
        obj = TwitterMonitorOutput(target="@test", backend="twscrape", tweets=[], raw_count=5, kept_count=3)
        d = to_dict(obj)
        assert d["target"] == "@test"
        assert d["kept_count"] == 3

    def test_from_dict(self):
        d = {"target": "@test", "backend": "twscrape", "tweets": [], "raw_count": 5, "kept_count": 3}
        obj = from_dict(d)
        assert obj.target == "@test"
