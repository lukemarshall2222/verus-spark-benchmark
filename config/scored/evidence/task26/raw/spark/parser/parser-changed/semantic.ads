package Semantic with SPARK_Mode is
   function Value return Integer is (2);
   function Valid (X : Integer) return Boolean is (X >= 0);
   subtype Positive_Value is Integer with Dynamic_Predicate => Positive_Value > 0;
   procedure Step (X : in out Integer) with Pre => X > 0, Post => X = X'Old + 1;
   type Box is record N : Integer; end record with Type_Invariant => Box.N >= 0;
   function Ghost_Value return Integer is (2) with Ghost;
end Semantic;
