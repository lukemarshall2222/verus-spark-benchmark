package Semantic
  with SPARK_Mode
is
   function Value return Integer
   is (1);
   function Valid (X : Integer) return Boolean
   is (X > 0);
   subtype Positive_Value is Integer
   with Dynamic_Predicate => Positive_Value > 0;
   procedure Step (X : in out Integer)
   with Pre => X > 0, Post => X = X'Old + 1;
end Semantic;

